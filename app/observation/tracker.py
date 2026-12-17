import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from app.config import (
    OBSERVATION_HORIZON_RULES,
    OBSERVATION_INTERVALS,
    OBSERVATION_SECONDS,
)
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.observability import get_logger, increment, wallet_label
from app.observation.horizons import (
    normalize_intervals,
    resolve_observation_intervals,
)

log = get_logger(__name__)

StateCollector = Callable[[EntrySnapshot], Awaitable[dict[str, Any]]]

# A checkpoint captured this long after its entry is not a live observation;
# it is a replay of a historical transaction whose window has already passed.
STALE_ENTRY_GRACE_SECONDS = 5.0

# A checkpoint that is already this late is not the state at its target time.
# Skip it rather than mislabel a delayed capture.
MAX_CHECKPOINT_LATENESS_SECONDS = 5.0


async def observe_entry(
    entry_snapshot: EntrySnapshot,
    repository: TradeRepository,
    state_collector: StateCollector,
    *,
    intervals: Sequence[int] | None = None,
    program: str | None = None,
    horizon_rules: Mapping[str, Sequence[int]] | None = None,
    default_intervals: Sequence[int] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> None:
    """Capture immutable token-state checkpoints using target-time scheduling.
    
    Calculates each checkpoint time as entry_time + interval to prevent scheduling drift.
    Records both target and actual capture times for scheduling accuracy analysis.
    Aggregates observed trade activity (volumes and counts) from raw events.
    """
    # Entry is the T+0 reference point
    # Use transaction_time (blockTime) as the anchor, not observed_at
    # This ensures activity windows include the entry trade itself
    if entry_snapshot.transaction_time is None:
        increment("observations_skipped", reason="missing_transaction_time")
        log.warning(
            "observation_skipped",
            wallet=wallet_label(entry_snapshot.wallet_address),
            mint=entry_snapshot.token_mint,
            signature=entry_snapshot.transaction_signature,
            reason="missing_transaction_time",
        )
        return

    if intervals is not None:
        resolved_intervals = normalize_intervals(intervals)
    else:
        active_rules = (
            OBSERVATION_HORIZON_RULES if horizon_rules is None else horizon_rules
        )
        resolved_program = program
        if resolved_program is None and any(
            selector.startswith("program:") for selector in active_rules
        ):
            get_trade = getattr(repository, "get_trade", None)
            if get_trade is not None:
                trade = get_trade(
                    entry_snapshot.transaction_signature,
                    entry_snapshot.wallet_address,
                )
                if trade is not None:
                    resolved_program = trade.program
        resolved_intervals = normalize_intervals(
            resolve_observation_intervals(
                signature=entry_snapshot.transaction_signature,
                wallet_address=entry_snapshot.wallet_address,
                token_mint=entry_snapshot.token_mint,
                program=resolved_program,
                rules=active_rules,
                default_intervals=(
                    OBSERVATION_INTERVALS
                    if default_intervals is None
                    else default_intervals
                ),
            )
        )
    if not resolved_intervals:
        return

    entry_time = entry_snapshot.transaction_time
    entry_timestamp = entry_time.timestamp()

    # Backfilled transactions are processed long after they were confirmed.
    # Their checkpoints would all be captured in the present and mislabeled as
    # post-entry state, so refuse to start rather than persist fake data.
    age_seconds = clock().timestamp() - entry_timestamp
    if age_seconds > resolved_intervals[-1] + STALE_ENTRY_GRACE_SECONDS:
        repository.skip_observation(
            entry_snapshot.entry_key,
            reason="stale_entry",
            intervals=resolved_intervals,
        )
        increment("observations_skipped", reason="stale_entry")
        log.warning(
            "observation_skipped",
            wallet=wallet_label(entry_snapshot.wallet_address),
            mint=entry_snapshot.token_mint,
            signature=entry_snapshot.transaction_signature,
            reason="stale_entry",
            age_seconds=round(age_seconds),
            window_seconds=resolved_intervals[-1],
        )
        return

    repository.start_observation(
        Trade(
            signature=entry_snapshot.transaction_signature,
            timestamp=None,
            wallet=entry_snapshot.wallet_address,
            side="buy",
            mint=entry_snapshot.token_mint,
            sol_amount=entry_snapshot.sol_spent,
            token_amount=entry_snapshot.token_amount,
        ),
        resolved_intervals[-1],
        intervals=resolved_intervals,
    )
    increment("observations_started")

    try:
        previous_timestamp: float | None = None
        for elapsed_seconds in resolved_intervals:
            # Calculate target time relative to entry
            target_timestamp = entry_timestamp + elapsed_seconds
            target_time = datetime.fromtimestamp(target_timestamp, tz=timezone.utc)
            
            # Sleep until target time
            now = clock()
            sleep_duration = (target_time - now).total_seconds()
            if sleep_duration > 0:
                await sleep(sleep_duration)
            
            # Capture state at actual time
            actual_time = clock()
            lateness = (actual_time - target_time).total_seconds()
            if lateness > MAX_CHECKPOINT_LATENESS_SECONDS:
                increment("checkpoints_skipped", reason="late_checkpoint")
                log.warning(
                    "checkpoint_skipped",
                    wallet=wallet_label(entry_snapshot.wallet_address),
                    mint=entry_snapshot.token_mint,
                    signature=entry_snapshot.transaction_signature,
                    reason="late_checkpoint",
                    elapsed_seconds=elapsed_seconds,
                    lateness_seconds=round(lateness, 3),
                )
                continue
            try:
                state = await state_collector(entry_snapshot)
            except Exception as error:
                state = {
                    "source": "error",
                    "raw_reference": {
                        "error": type(error).__name__,
                        "message": str(error)[:500],
                    },
                }
            
            # Cumulative activity from entry to this checkpoint, plus the
            # volume inside just this interval. Both are gross SOL flows.
            market_data_time = state.get("market_data_time")
            market_data_age_ms = None
            if isinstance(market_data_time, datetime):
                market_data_age_ms = round(
                    (actual_time - market_data_time).total_seconds() * 1000,
                    2,
                )
            current_timestamp = entry_timestamp + elapsed_seconds
            activity = repository.get_activity_in_window(
                mint=entry_snapshot.token_mint,
                wallet=entry_snapshot.wallet_address,
                start_time=entry_timestamp,
                end_time=current_timestamp,
                include_start=True,
                basis="gross",
            )
            interval_activity = repository.get_activity_in_window(
                mint=entry_snapshot.token_mint,
                wallet=entry_snapshot.wallet_address,
                start_time=(
                    entry_timestamp
                    if previous_timestamp is None
                    else previous_timestamp
                ),
                end_time=current_timestamp,
                include_start=previous_timestamp is None,
                basis="gross",
            )
            
            sources = state.get("sources") or {}
            saved = repository.save_observation_snapshot(
                ObservationSnapshot(
                    entry_snapshot_id=entry_snapshot.entry_key,
                    wallet_address=entry_snapshot.wallet_address,
                    token_mint=entry_snapshot.token_mint,
                    observed_at=actual_time,
                    target_at=target_time,
                    market_data_time=market_data_time,
                    market_data_age_ms=market_data_age_ms,
                    elapsed_seconds=elapsed_seconds,
                    price=state.get("price"),
                    market_cap=state.get("market_cap"),
                    market_cap_sol=state.get("market_cap_sol"),
                    liquidity=state.get("liquidity"),
                    liquidity_unit=state.get("liquidity_unit"),
                    liquidity_sol=state.get("liquidity_sol"),
                    price_sol=state.get("price_sol"),
                    bonding_curve_complete=state.get("bonding_curve_complete"),
                    virtual_sol_reserves=state.get("virtual_sol_reserves"),
                    virtual_token_reserves=state.get("virtual_token_reserves"),
                    buy_volume=activity.get("buy_volume"),
                    sell_volume=activity.get("sell_volume"),
                    total_volume=activity.get("total_volume"),
                    net_flow=activity.get("net_flow"),
                    buy_count=activity.get("buy_count"),
                    sell_count=activity.get("sell_count"),
                    interval_buy_volume=interval_activity.get("buy_volume"),
                    interval_sell_volume=interval_activity.get("sell_volume"),
                    interval_total_volume=interval_activity.get(
                        "total_volume"
                    ),
                    interval_net_flow=interval_activity.get("net_flow"),
                    interval_buy_count=interval_activity.get("buy_count"),
                    interval_sell_count=interval_activity.get("sell_count"),
                    volume_basis="gross_sol",
                    volume_source="observed_trades",
                    volume_start_at=entry_time,
                    volume_end_at=target_time,
                    source=state.get("source", "unknown"),
                    raw_reference={
                        **(state.get("raw_reference") or {}),
                        "fields": sources,
                    },
                )
            )
            if saved:
                increment("checkpoints_observed")
                log.info(
                    "checkpoint",
                    wallet=wallet_label(entry_snapshot.wallet_address),
                    mint=entry_snapshot.token_mint,
                    signature=entry_snapshot.transaction_signature,
                    elapsed_seconds=elapsed_seconds,
                    target=target_time.isoformat(),
                    actual=actual_time.isoformat(),
                    source=state.get("source", "unknown"),
                    price=state.get("price"),
                    buy_volume=activity.get("buy_volume"),
                    sell_volume=activity.get("sell_volume"),
                    interval_buy_volume=interval_activity.get("buy_volume"),
                    interval_sell_volume=interval_activity.get("sell_volume"),
                )
            previous_timestamp = current_timestamp
    finally:
        repository.finish_observation(entry_snapshot.entry_key)


async def observe_buy(
    trade: Trade,
    repository: TradeRepository,
    duration_seconds: int = OBSERVATION_SECONDS,
) -> None:
    repository.start_observation(trade, duration_seconds)
    try:
        await asyncio.sleep(duration_seconds)
    finally:
        repository.finish_observation(f"{trade.signature}:{trade.wallet}")


def start_buy_observation(
    trade: Trade,
    repository: TradeRepository,
    duration_seconds: int = OBSERVATION_SECONDS,
) -> asyncio.Task:
    return asyncio.create_task(observe_buy(trade, repository, duration_seconds))
