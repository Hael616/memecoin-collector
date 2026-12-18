import asyncio
import json
import time
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx
import websockets

from app.config import (
    DATABASE_PATH,
    METRICS_SUMMARY_SECONDS,
    OBSERVE_AFTER_SELL,
    RPC_HEALTH_CHECK_SECONDS,
    SIGNATURE_BACKFILL_LIMIT,
    SIGNATURE_BACKFILL_MAX_PER_CYCLE,
    SIGNATURE_BACKFILL_SECONDS,
    WALLET_ADDRESS,
    WALLET_ADDRESSES,
)
from app.database.repositories import TradeRepository
from app.database.wallets import watched_wallets
from app.detection.amm_parser import (
    apply_quote_price_sol,
    apply_virtual_quote_reserves,
)
from app.detection.dex_parser import DEX_PROGRAMS
from app.detection.sol_parser import PARSER_VERSION, get_trade_summary
from app.models.trade import Trade
from app.observability import (
    configure_logging,
    get_logger,
    increment,
    metrics_reporter,
    set_wallet_labels,
    wallet_label,
)
from app.observation.tracker import observe_entry
from app.snapshots.entry_snapshot import create_entry_snapshot
from app.sources.ingest import (
    ProcessFn,
    SignatureEvent,
    SignatureIngestQueue,
)
from app.sources.market_data import MarketDataLayer
from app.sources.rpc import connect_websocket, health_check_loop, rpc_pool
from app.sources.solana import (
    get_recent_signatures,
    get_transaction_with_retries,
    rpc_cooldown_remaining,
)

log = get_logger(__name__)


def format_timestamp(timestamp: int | None) -> str:
    if timestamp is None:
        return "unknown"

    from datetime import datetime, timezone

    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )


def transaction_account_candidates(transaction: dict) -> list[str]:
    message = transaction.get("message") or transaction.get("transaction", {}).get(
        "message", {}
    )
    candidates = []
    for account in message.get("accountKeys") or []:
        address = account.get("pubkey") if isinstance(account, dict) else account
        if address:
            candidates.append(address)
    return candidates


def contains_trade_log(logs: list[str] | None) -> bool:
    trade_instructions = (
        "Instruction: Buy",
        "Instruction: BuyV2",
        "Instruction: BuyExactQuoteIn",
        "Instruction: BuyExactQuoteInV2",
        "Instruction: Sell",
        "Instruction: SellV2",
        "Instruction: SellExactQuoteIn",
    )
    log_lines = logs or []
    if any(
        any(instruction in log for instruction in trade_instructions)
        for log in log_lines
    ):
        return True
    return any(
        f"Program {program_id} invoke" in log
        for log in log_lines
        for program_id in DEX_PROGRAMS
    )


async def _record_trade_summary(
    summary: dict[str, Any],
    *,
    signature: str,
    transaction: dict[str, Any],
    latency_ms: dict[str, Any],
    timing: dict[str, datetime | None],
    repository: TradeRepository,
    market_data: MarketDataLayer,
    http_client: httpx.AsyncClient,
    observation_tasks: set[asyncio.Task],
    active_observations: dict[str, set[asyncio.Task]],
) -> None:
    """Persist one wallet's trade and start its entry observation."""
    trade = Trade.from_summary(summary, latency_ms=latency_ms)
    repository.save_trade(trade)
    increment("trades_parsed", side=trade.side)
    log.info(
        "trade",
        wallet=wallet_label(trade.wallet),
        mint=trade.mint,
        signature=trade.signature,
        side=trade.side,
        sol=trade.sol_amount,
        gross=trade.gross_sol,
        fee=trade.fee_sol,
        net=trade.net_sol,
        tx_fee=trade.tx_fee_sol,
        tokens=trade.token_amount,
        ingest_mode=latency_ms.get("ingest_mode"),
    )
    entry_snapshot = None
    if trade.side == "buy":
        observed_at = datetime.now(timezone.utc)
        account_candidates = transaction_account_candidates(transaction)
        await market_data.start_tracking(
            trade.mint,
            http_client,
            account_candidates,
            pool_address=summary.get("pool_address"),
        )
        try:
            entry_state = market_data.get_current_state(trade.mint)
            post_trade_state = summary.get("post_trade_state")
            if post_trade_state is not None:
                virtual_quote_reserves = entry_state.get(
                    "virtual_quote_reserves_ui"
                )
                if virtual_quote_reserves is not None:
                    post_trade_state = apply_virtual_quote_reserves(
                        post_trade_state, virtual_quote_reserves
                    )
            if (
                post_trade_state is not None
                and post_trade_state.get("price_sol") is None
                and post_trade_state.get("price_quote") is not None
                and post_trade_state.get("quote_mint")
            ):
                quote_price_sol = await market_data.get_quote_price_sol(
                    post_trade_state["quote_mint"], http_client
                )
                post_trade_state = apply_quote_price_sol(
                    post_trade_state, quote_price_sol
                )
            if post_trade_state:
                token_supply = entry_state.get("token_total_supply_ui")
                if token_supply is None:
                    # The curve read can fail under RPC throttling; mint supply
                    # is cached separately and is enough to price the entry.
                    metadata = await market_data.onchain.get_mint_metadata(
                        trade.mint, http_client
                    )
                    if metadata is not None:
                        token_supply = Decimal(metadata["supply"]) / (
                            Decimal(10) ** metadata["decimals"]
                        )
                entry_state = {**entry_state, **post_trade_state}
                if (
                    token_supply is not None
                    and post_trade_state.get("price_sol") is not None
                ):
                    entry_state["market_cap_sol"] = (
                        token_supply * post_trade_state["price_sol"]
                    )
                entry_state["source"] = "solana"
                entry_state["raw_reference"] = {
                    **entry_state.get("raw_reference", {}),
                    "trade_event": {
                        "signature": trade.signature,
                        "slot": transaction.get("slot"),
                        "timestamp": summary.get("timestamp"),
                    },
                }
                entry_state["sources"] = {
                    **entry_state.get("sources", {}),
                    "price_sol": "solana_trade_event",
                    "market_cap_sol": "solana_trade_event",
                    "liquidity_sol": "solana_trade_event",
                    "virtual_sol_reserves": "solana_trade_event",
                    "virtual_token_reserves": "solana_trade_event",
                }
            entry_snapshot = create_entry_snapshot(
                trade,
                observed_at=observed_at,
                snapshot_created_at=datetime.now(timezone.utc),
                slot=transaction.get("slot"),
                raw_reference={
                    "signature": trade.signature,
                    "onchain": entry_state.get("raw_reference"),
                },
                onchain_state=entry_state,
                timing=timing,
            )
            repository.save_entry_snapshot(entry_snapshot)
            increment("entries_saved")
            log.info(
                "entry",
                wallet=wallet_label(trade.wallet),
                mint=trade.mint,
                signature=trade.signature,
                token_price_sol=entry_snapshot.token_price_sol_at_entry,
                gross_price_sol=entry_snapshot.token_price_sol_at_entry_gross,
                fee_sol=entry_snapshot.fee_sol,
                curve_price_sol=entry_state.get("price_sol"),
                market_cap_sol=entry_snapshot.market_cap_sol_at_entry,
                liquidity_sol=entry_snapshot.liquidity_sol_at_entry,
            )
        except Exception:
            await market_data.stop_tracking(trade.mint)
            raise

    if trade.side == "sell":
        await handle_sell_observation(
            trade.mint,
            market_data,
            active_observations,
        )

    if entry_snapshot is not None:
        async def collect_state(snapshot):
            return market_data.get_current_state(snapshot.token_mint)

        task = asyncio.create_task(
            observe_entry(entry_snapshot, repository, collect_state)
        )
        observation_tasks.add(task)
        active_observations.setdefault(entry_snapshot.token_mint, set()).add(task)
        task.add_done_callback(observation_tasks.discard)
        task.add_done_callback(
            lambda completed, mint=entry_snapshot.token_mint: release_observation(
                completed,
                mint,
                market_data,
                active_observations,
            )
        )


async def process_signature(
    signature: str,
    received_wall_time: float,
    received_monotonic: float,
    *,
    http_client: httpx.AsyncClient,
    repository: TradeRepository,
    market_data: MarketDataLayer,
    observation_tasks: set[asyncio.Task],
    active_observations: dict[str, set[asyncio.Task]],
    rpc_slots: asyncio.Semaphore,
    wallet_addresses: Sequence[str] | None = None,
    ingest_mode: str = "wss",
) -> bool:
    signature_received_at = (
        datetime.fromtimestamp(received_wall_time, tz=timezone.utc)
        if received_wall_time
        else None
    )
    retrieval_started_at = datetime.now(timezone.utc)
    async with rpc_slots:
        transaction, attempts = await get_transaction_with_retries(
            signature, http_client
        )
    if transaction is None:
        increment("rpc_fetch_failed")
        log.warning(
            "transaction_fetch_failed",
            signature=signature,
            attempts=attempts,
            reason="transaction_unavailable",
        )
        return False

    retrieval_completed_at = datetime.now(timezone.utc)
    rpc_finished = time.monotonic()
    repository.save_raw_transaction(
        signature, transaction, parser_version=PARSER_VERSION
    )
    wallets = (
        tuple(wallet_addresses)
        if wallet_addresses
        else ((WALLET_ADDRESS,) if WALLET_ADDRESS else ())
    )
    summaries: list[dict[str, Any]] = []
    candidates_without_mint = 0
    for wallet_address in wallets:
        candidate = get_trade_summary(
            transaction,
            wallet_address,
            signature=signature,
        )
        if candidate is None:
            continue
        if candidate.get("mint"):
            summaries.append(candidate)
        else:
            candidates_without_mint += 1
    parser_finished = time.monotonic()
    parsed_at = datetime.now(timezone.utc)
    repository.mark_signature_seen(signature, wallets)
    if candidates_without_mint:
        increment("trades_skipped", reason="no_mint")
        log.warning(
            "trade_skipped",
            signature=signature,
            reason="no_mint",
            count=candidates_without_mint,
        )
    if not summaries:
        return True

    settled: list[dict[str, Any]] = []
    for summary in summaries:
        if (
            summary.get("gross_sol") is not None
            and summary.get("net_sol") is not None
            and summary["gross_sol"] <= 0
            and summary["net_sol"] <= 0
        ):
            increment("trades_skipped", reason="no_sol_settlement")
            log.warning(
                "trade_skipped",
                wallet=wallet_label(summary["wallet"]),
                mint=summary.get("mint"),
                signature=signature,
                reason="no_sol_settlement",
            )
        else:
            settled.append(summary)
    if not settled:
        return True

    detected_at = datetime.now(timezone.utc)
    block_time = transaction.get("blockTime")
    latency_ms = {
        "ingest_mode": ingest_mode,
        "block_to_wss_ms": (
            round((received_wall_time - block_time) * 1000, 2)
            if ingest_mode == "wss" and block_time is not None
            else None
        ),
        "wss_to_rpc_ms": (
            round((rpc_finished - received_monotonic) * 1000, 2)
            if ingest_mode == "wss"
            else None
        ),
        "rpc_to_parser_ms": round((parser_finished - rpc_finished) * 1000, 2),
        "retrieval_ms": round(
            (retrieval_completed_at - retrieval_started_at).total_seconds()
            * 1000,
            2,
        ),
        "retrieval_to_parser_ms": round(
            (parsed_at - retrieval_completed_at).total_seconds() * 1000, 2
        ),
        "parser_to_detection_ms": round(
            (detected_at - parsed_at).total_seconds() * 1000, 2
        ),
        "signature_to_retrieval_ms": (
            round(
                (retrieval_completed_at - signature_received_at).total_seconds()
                * 1000,
                2,
            )
            if signature_received_at is not None
            else None
        ),
        "signature_received_at": (
            signature_received_at.isoformat()
            if signature_received_at is not None
            else None
        ),
        "retrieval_started_at": retrieval_started_at.isoformat(),
        "retrieval_completed_at": retrieval_completed_at.isoformat(),
        "parsed_at": parsed_at.isoformat(),
        "detected_at": detected_at.isoformat(),
        "rpc_attempts": attempts,
    }
    timing = {
        "signature_received_at": signature_received_at,
        "retrieval_started_at": retrieval_started_at,
        "retrieval_completed_at": retrieval_completed_at,
        "parsed_at": parsed_at,
        "detected_at": detected_at,
    }
    for summary in settled:
        await _record_trade_summary(
            summary,
            signature=signature,
            transaction=transaction,
            latency_ms=latency_ms,
            timing=timing,
            repository=repository,
            market_data=market_data,
            http_client=http_client,
            observation_tasks=observation_tasks,
            active_observations=active_observations,
        )
    return True


async def handle_sell_observation(
    mint: str,
    market_data: MarketDataLayer,
    active_observations: dict[str, set[asyncio.Task]],
    *,
    observe_after_sell: bool = OBSERVE_AFTER_SELL,
) -> None:
    """Decide whether a sell ends the token's observation window.

    The collector measures post-entry token behavior, so by default the
    remaining checkpoints still run after the wallet exits. Set
    OBSERVE_AFTER_SELL=0 to stop at the sell and free the poller early.
    """
    tasks = active_observations.get(mint, set())
    if observe_after_sell:
        if tasks:
            log.info(
                "observation_continues",
                mint=mint,
                reason="observe_after_sell",
            )
        return

    active_observations.pop(mint, None)
    for task in tasks:
        task.cancel()
    await market_data.stop_tracking(mint)
    if tasks:
        log.info(
            "observation_stopped",
            mint=mint,
            reason="sold",
        )


def release_observation(
    task: asyncio.Task,
    mint: str,
    market_data: MarketDataLayer,
    active_observations: dict[str, set[asyncio.Task]],
) -> None:
    """Stop mint tracking only when its last observation finishes.

    Several buys of the same mint can each open an observation window. An
    earlier window finishing must not tear down the shared refresh poller that
    the remaining windows still use.
    """
    tasks = active_observations.get(mint)
    if tasks is None:
        return
    tasks.discard(task)
    if tasks:
        return
    active_observations.pop(mint, None)
    asyncio.create_task(market_data.stop_tracking(mint))


def _record_backfill_cycle(
    repository: Any,
    *,
    started_at: datetime,
    mode: str,
    status: str,
    error_name: str | None,
    wallets_checked: int,
    signatures_scheduled: int,
    signatures_seen: int,
    signatures_blocked: int,
    signatures_invalid: int,
    deferred_queue_full: bool,
    cooldown_stopped: bool,
    next_index: int,
) -> None:
    save = getattr(repository, "save_backfill_cycle", None)
    if not callable(save):
        return
    try:
        save(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            mode=mode,
            wallets_checked=wallets_checked,
            signatures_scheduled=signatures_scheduled,
            signatures_seen=signatures_seen,
            signatures_blocked=signatures_blocked,
            signatures_invalid=signatures_invalid,
            deferred_queue_full=deferred_queue_full,
            cooldown_stopped=cooldown_stopped,
            next_index=next_index,
            status=status,
            error=error_name,
        )
    except Exception as error:
        log.warning(
            "backfill_cycle_record_failed",
            error=type(error).__name__,
        )


async def backfill_cycle(
    *,
    http_client: httpx.AsyncClient,
    repository: TradeRepository,
    ingest: SignatureIngestQueue,
    wallets: Sequence[str],
    start_index: int,
    max_per_cycle: int,
    mode: str = "periodic",
) -> int:
    """Schedule at most `max_per_cycle` signatures, rotating wallet priority.

    The limit is global across wallets: with several watched wallets, a
    per-wallet limit multiplies RPC traffic and starves all of them when the
    endpoint throttles. The next cycle starts at the next wallet so no wallet
    is permanently skipped.
    """
    started_at = datetime.now(timezone.utc)
    next_index = (start_index + 1) % len(wallets) if wallets else 0
    wallets_checked = 0
    scheduled = 0
    signatures_seen = 0
    signatures_blocked = 0
    signatures_invalid = 0
    deferred_queue_full = False
    cooldown_stopped = False
    status = "ok"
    error_name: str | None = None
    try:
        if not wallets:
            return 0

        ordered = list(wallets[start_index:]) + list(wallets[:start_index])
        for wallet_address in ordered:
            if scheduled >= max_per_cycle:
                break
            if rpc_cooldown_remaining() > 0:
                cooldown_stopped = True
                break

            wallets_checked += 1
            remaining = max_per_cycle - scheduled
            recent = await get_recent_signatures(
                wallet_address,
                http_client,
                limit=max(1, min(SIGNATURE_BACKFILL_LIMIT, remaining)),
            )
            # getSignaturesForAddress returns newest first; replay oldest first so
            # buys are scheduled before the sells that close them.
            for item in reversed(recent):
                if scheduled >= max_per_cycle:
                    break
                signature = item.get("signature")
                if not signature:
                    signatures_invalid += 1
                    continue
                if ingest.blocked(signature):
                    signatures_blocked += 1
                    continue
                if repository.has_seen_signature(signature, wallet_address):
                    signatures_seen += 1
                    continue
                event = SignatureEvent(
                    signature=signature,
                    received_wall_time=time.time(),
                    received_monotonic=time.monotonic(),
                    ingest_mode="backfill",
                    wallet=wallet_address,
                )
                if not ingest.enqueue(event):
                    increment("backfill_deferred", reason="queue_full")
                    deferred_queue_full = True
                    status = "queue_full"
                    return next_index
                increment("signatures_received", source="backfill")
                scheduled += 1

            if rpc_cooldown_remaining() > 0:
                cooldown_stopped = True
                break
        if cooldown_stopped:
            status = "cooldown"
        return next_index
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception as error:
        status = "error"
        error_name = type(error).__name__
        raise
    finally:
        if status != "cancelled":
            _record_backfill_cycle(
                repository,
                started_at=started_at,
                mode=mode,
                status=status,
                error_name=error_name,
                wallets_checked=wallets_checked,
                signatures_scheduled=scheduled,
                signatures_seen=signatures_seen,
                signatures_blocked=signatures_blocked,
                signatures_invalid=signatures_invalid,
                deferred_queue_full=deferred_queue_full,
                cooldown_stopped=cooldown_stopped,
                next_index=next_index,
            )


async def backfill_signatures(
    *,
    http_client: httpx.AsyncClient,
    repository: TradeRepository,
    ingest: SignatureIngestQueue,
    wallets: Sequence[str] = WALLET_ADDRESSES,
    max_per_cycle: int = SIGNATURE_BACKFILL_MAX_PER_CYCLE,
) -> None:
    start_index = 0
    while True:
        if rpc_cooldown_remaining() > 0:
            await asyncio.sleep(max(SIGNATURE_BACKFILL_SECONDS, 1.0))
            continue
        start_index = await backfill_cycle(
            http_client=http_client,
            repository=repository,
            ingest=ingest,
            wallets=wallets,
            start_index=start_index,
            max_per_cycle=max_per_cycle,
        )
        await asyncio.sleep(SIGNATURE_BACKFILL_SECONDS)


async def backfill_initial(
    *,
    http_client: httpx.AsyncClient,
    repository: TradeRepository,
    ingest: SignatureIngestQueue,
    wallets: Sequence[str],
    max_per_cycle: int = SIGNATURE_BACKFILL_MAX_PER_CYCLE,
) -> None:
    """Run one rotating pass over wallets when periodic backfill is off.

    This gives a collector auto-started by the dashboard recent historical
    trades without enabling continuous polling or ignoring RPC cooldowns.
    """
    if not wallets:
        return
    start_index = 0
    for _ in range(len(wallets)):
        if rpc_cooldown_remaining() > 0:
            break
        try:
            start_index = await backfill_cycle(
                http_client=http_client,
                repository=repository,
                ingest=ingest,
                wallets=wallets,
                start_index=start_index,
                max_per_cycle=max_per_cycle,
                mode="initial",
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning(
                "backfill_failed",
                reason="initial_backfill",
                error=type(error).__name__,
            )
            break
        await asyncio.sleep(0)


def subscription_requests(wallets: Sequence[str]) -> list[dict]:
    """Build one logs subscription per wallet.

    Solana's logsSubscribe accepts a single address in `mentions`; multiple
    addresses in one request are rejected by the RPC.
    """
    return [
        {
            "jsonrpc": "2.0",
            "id": index,
            "method": "logsSubscribe",
            "params": [
                {"mentions": [wallet]},
                {"commitment": "confirmed"},
            ],
        }
        for index, wallet in enumerate(wallets, start=1)
    ]


async def subscribe_wallets(
    websocket: Any,
    wallets: Sequence[str],
) -> dict[int, str]:
    """Subscribe to every wallet, keeping the endpoint's subscription map."""
    subscription_wallets: dict[int, str] = {}
    for request in subscription_requests(wallets):
        await websocket.send(json.dumps(request))
        response = json.loads(await websocket.recv())
        if response.get("error") is not None:
            log.warning(
                "subscription_failed",
                wallet=wallet_label(request["params"][0]["mentions"][0]),
                reason="subscription_error",
                error=str(response["error"])[:160],
            )
            continue
        subscription_id = response.get("result")
        if isinstance(subscription_id, int):
            subscription_wallets[subscription_id] = request["params"][0][
                "mentions"
            ][0]
    if not subscription_wallets:
        raise ValueError("No wallet subscriptions succeeded")
    return subscription_wallets


def make_event_processor(
    *,
    http_client: httpx.AsyncClient,
    repository: TradeRepository,
    market_data: MarketDataLayer,
    observation_tasks: set[asyncio.Task],
    active_observations: dict[str, set[asyncio.Task]],
    rpc_slots: asyncio.Semaphore,
    wallets: Sequence[str],
) -> ProcessFn:
    async def process_event(event: SignatureEvent) -> bool:
        return await process_signature(
            event.signature,
            event.received_wall_time,
            event.received_monotonic,
            http_client=http_client,
            repository=repository,
            market_data=market_data,
            observation_tasks=observation_tasks,
            active_observations=active_observations,
            rpc_slots=rpc_slots,
            wallet_addresses=wallets,
            ingest_mode=event.ingest_mode,
        )

    return process_event


async def monitor_wallet(
    database_path: str = DATABASE_PATH,
    *,
    backfill_on_start: bool = False,
):
    wallets = watched_wallets(database_path, WALLET_ADDRESSES)
    if not wallets:
        raise ValueError("No wallets configured")

    configure_logging()
    set_wallet_labels(wallets)
    repository = TradeRepository(database_path)
    market_data = MarketDataLayer()
    observation_tasks = set()
    active_observations: dict[str, set[asyncio.Task]] = {}

    for connection_attempt in range(3):
        try:
            async with httpx.AsyncClient(timeout=10.0) as http_client:
                websocket, provider = await connect_websocket(rpc_pool)
                try:
                    subscription_wallets = await subscribe_wallets(
                        websocket, wallets
                    )
                    log.info(
                        "monitor_started",
                        wallets=len(subscription_wallets),
                        provider=provider.label,
                    )
                    rpc_slots = asyncio.Semaphore(1)

                    ingest = SignatureIngestQueue(
                        make_event_processor(
                            http_client=http_client,
                            repository=repository,
                            market_data=market_data,
                            observation_tasks=observation_tasks,
                            active_observations=active_observations,
                            rpc_slots=rpc_slots,
                            wallets=wallets,
                        )
                    )
                    await ingest.start()
                    backfill_task = None
                    initial_backfill_task = None
                    if SIGNATURE_BACKFILL_SECONDS > 0:
                        backfill_task = asyncio.create_task(
                            backfill_signatures(
                                http_client=http_client,
                                repository=repository,
                                ingest=ingest,
                                wallets=wallets,
                            )
                        )
                    elif backfill_on_start:
                        initial_backfill_task = asyncio.create_task(
                            backfill_initial(
                                http_client=http_client,
                                repository=repository,
                                ingest=ingest,
                                wallets=wallets,
                            )
                        )
                    metrics_task = None
                    if METRICS_SUMMARY_SECONDS > 0:
                        metrics_task = asyncio.create_task(
                            metrics_reporter(METRICS_SUMMARY_SECONDS)
                        )
                    health_task = None
                    if RPC_HEALTH_CHECK_SECONDS > 0:
                        health_task = asyncio.create_task(
                            health_check_loop(
                                rpc_pool,
                                http_client,
                                RPC_HEALTH_CHECK_SECONDS,
                            )
                        )

                    try:
                        while True:
                            message = await websocket.recv()
                            data = json.loads(message)

                            if "params" not in data:
                                continue

                            result = data["params"].get("result")
                            if not result:
                                continue

                            wallet_address = subscription_wallets.get(
                                data["params"].get("subscription")
                            )
                            if wallet_address is None:
                                continue

                            value = result.get("value") or {}
                            if value.get("err") is not None:
                                continue

                            if not contains_trade_log(value.get("logs")):
                                continue

                            signature = value.get("signature")
                            if not signature or ingest.blocked(signature):
                                continue
                            event = SignatureEvent(
                                signature=signature,
                                received_wall_time=time.time(),
                                received_monotonic=time.monotonic(),
                                ingest_mode="wss",
                                wallet=wallet_address,
                            )
                            if ingest.enqueue(event):
                                increment("signatures_received", source="wss")
                    finally:
                        if backfill_task is not None:
                            backfill_task.cancel()
                            await asyncio.gather(
                                backfill_task, return_exceptions=True
                            )
                        if initial_backfill_task is not None:
                            initial_backfill_task.cancel()
                            await asyncio.gather(
                                initial_backfill_task, return_exceptions=True
                            )
                        if metrics_task is not None:
                            metrics_task.cancel()
                            await asyncio.gather(
                                metrics_task, return_exceptions=True
                            )
                        if health_task is not None:
                            health_task.cancel()
                            await asyncio.gather(
                                health_task, return_exceptions=True
                            )
                        await ingest.stop()
                finally:
                    await websocket.close()
        except (
            ConnectionError,
            OSError,
            TimeoutError,
            websockets.WebSocketException,
        ) as error:
            log.warning(
                "websocket_retry",
                attempt=connection_attempt + 1,
                max_attempts=3,
                reason="connection_failed",
                error=str(error)[:200],
            )
            if connection_attempt == 2:
                raise
            await asyncio.sleep(2)
