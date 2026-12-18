import asyncio
from decimal import Decimal

import pytest

from app.config import ORCA_WHIRLPOOL_PROGRAM_ID, RAYDIUM_AMM_PROGRAM_ID
from app.observability import reset_metrics, set_wallet_labels, snapshot
from app.sources import pumpfun
from app.sources.ingest import SignatureIngestQueue


def make_transaction() -> dict:
    return {
        "slot": 123,
        "blockTime": 1_710_000_000,
        "message": {"accountKeys": ["account-a", {"pubkey": "account-b"}]},
    }


def make_summary(side: str = "buy", **overrides) -> dict:
    summary = {
        "signature": "sig",
        "timestamp": 1_710_000_000,
        "wallet": "wallet",
        "side": side,
        "mint": "mint",
        "sol_amount": 0.009876542,
        "gross_sol": 0.01,
        "fee_sol": 0.000123458,
        "net_sol": 0.009876542,
        "tx_fee_sol": 0.000045,
        "token_amount": 100.0,
        "token_decimals": 6,
        "program": "pump.fun",
        "post_trade_state": None,
        "pool_address": None,
    }
    summary.update(overrides)
    return summary


class FakeRepository:
    def __init__(self):
        self.trades = []
        self.entries = []
        self.raw_transactions = []

    def save_trade(self, trade):
        self.trades.append(trade)

    def save_entry_snapshot(self, entry):
        self.entries.append(entry)

    def save_raw_transaction(self, signature, transaction, *, parser_version=None):
        self.raw_transactions.append(
            (signature, transaction, parser_version)
        )

    def has_trade(self, signature, wallet=None):
        return False

    def has_seen_signature(self, signature, wallet):
        return self.has_trade(signature, wallet)

    def mark_signature_seen(self, signature, wallets):
        return None


class FakeOnChain:
    def __init__(self, metadata=None):
        self.metadata = metadata
        self.calls = []

    async def get_mint_metadata(self, mint, client):
        self.calls.append(mint)
        return self.metadata


class FakeMarketData:
    def __init__(
        self,
        state=None,
        *,
        quote_price=Decimal("800"),
        metadata=None,
        fail_state=False,
    ):
        self.state = state or {}
        self.quote_price = quote_price
        self.fail_state = fail_state
        self.started = []
        self.stopped = []
        self.quote_calls = []
        self.onchain = FakeOnChain(metadata)

    async def start_tracking(
        self, mint, client, account_candidates, *, pool_address=None
    ):
        self.started.append((mint, account_candidates, pool_address))

    async def stop_tracking(self, mint):
        self.stopped.append(mint)

    def get_current_state(self, mint):
        if self.fail_state:
            raise RuntimeError("state unavailable")
        return dict(self.state)

    async def get_quote_price_sol(self, quote_mint, client):
        self.quote_calls.append(quote_mint)
        return self.quote_price


async def run_process(
    monkeypatch,
    *,
    summary,
    transaction=None,
    repository=None,
    market_data=None,
    observation_tasks=None,
    active_observations=None,
    ingest_mode="wss",
):
    transaction = transaction or make_transaction()
    repository = repository or FakeRepository()
    market_data = market_data or FakeMarketData()
    observation_tasks = observation_tasks if observation_tasks is not None else set()
    active_observations = (
        active_observations if active_observations is not None else {}
    )

    async def fake_get_transaction(signature, client):
        return transaction, 1

    def fake_summary(transaction, wallet_address, signature=None):
        return summary

    monkeypatch.setattr(
        pumpfun, "get_transaction_with_retries", fake_get_transaction
    )
    monkeypatch.setattr(pumpfun, "get_trade_summary", fake_summary)

    result = await pumpfun.process_signature(
        "sig",
        1_710_000_001.0,
        0.0,
        http_client=object(),
        repository=repository,
        market_data=market_data,
        observation_tasks=observation_tasks,
        active_observations=active_observations,
        rpc_slots=asyncio.Semaphore(1),
        wallet_addresses=("wallet",),
        ingest_mode=ingest_mode,
    )
    return result, repository, market_data, observation_tasks, active_observations


async def cancel_observations(active_observations):
    tasks = [
        task
        for task_set in active_observations.values()
        for task in task_set
    ]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    await asyncio.sleep(0)


def test_subscription_requests_are_one_per_wallet():
    requests = pumpfun.subscription_requests(("wallet-a", "wallet-b"))

    assert [request["id"] for request in requests] == [1, 2]
    assert [
        request["params"][0]["mentions"] for request in requests
    ] == [["wallet-a"], ["wallet-b"]]


def test_format_timestamp():
    assert pumpfun.format_timestamp(None) == "unknown"
    assert pumpfun.format_timestamp(0) == "1970-01-01 00:00:00 UTC"


def test_contains_trade_log():
    assert pumpfun.contains_trade_log(["Program log: Instruction: BuyV2"])
    assert pumpfun.contains_trade_log(["Program log: Instruction: Sell"])
    assert pumpfun.contains_trade_log(
        [f"Program {RAYDIUM_AMM_PROGRAM_ID} invoke [1]"]
    )
    assert pumpfun.contains_trade_log(
        [f"Program {ORCA_WHIRLPOOL_PROGRAM_ID} invoke [1]"]
    )
    assert not pumpfun.contains_trade_log(["Program log: Instruction: Transfer"])
    assert not pumpfun.contains_trade_log(None)


def test_transaction_account_candidates_supports_both_shapes():
    assert pumpfun.transaction_account_candidates(make_transaction()) == [
        "account-a",
        "account-b",
    ]

    nested = {
        "transaction": {
            "message": {
                "accountKeys": ["account-c", {"pubkey": "account-d"}, {}]
            }
        }
    }
    assert pumpfun.transaction_account_candidates(nested) == [
        "account-c",
        "account-d",
    ]


def test_process_signature_returns_false_when_fetch_fails(monkeypatch):
    async def fake_get_transaction(signature, client):
        return None, 3

    monkeypatch.setattr(
        pumpfun, "get_transaction_with_retries", fake_get_transaction
    )

    async def scenario():
        return await pumpfun.process_signature(
            "sig",
            0.0,
            0.0,
            http_client=object(),
            repository=FakeRepository(),
            market_data=FakeMarketData(),
            observation_tasks=set(),
            active_observations={},
            rpc_slots=asyncio.Semaphore(1),
        )

    assert asyncio.run(scenario()) is False


def test_process_signature_ignores_non_trades(monkeypatch):
    async def scenario(summary):
        result, repository, _, _, _ = await run_process(
            monkeypatch, summary=summary
        )
        assert result is True
        assert repository.trades == []
        assert repository.entries == []

    asyncio.run(scenario(None))
    asyncio.run(scenario({"mint": None}))


def test_process_signature_buy_saves_trade_and_entry(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)

    summary = make_summary(
        post_trade_state={
            "price_sol": Decimal("0.0000001"),
            "liquidity_sol": Decimal("10"),
        },
        pool_address="pool",
    )
    market_data = FakeMarketData(
        state={
            "token_total_supply_ui": Decimal("1000000000"),
            "raw_reference": {"curve": "account"},
            "sources": {"price_sol": "solana"},
        }
    )

    async def scenario():
        result, repository, runtime, tasks, active = await run_process(
            monkeypatch,
            summary=summary,
            market_data=market_data,
        )
        assert result is True
        assert len(repository.trades) == 1
        assert repository.trades[0].signature == "sig"
        assert len(repository.entries) == 1
        entry = repository.entries[0]
        assert entry.market_cap_sol_at_entry == Decimal("100.0")
        assert entry.signature_received_at is not None
        assert entry.retrieval_started_at is not None
        assert entry.retrieval_completed_at is not None
        assert entry.parsed_at is not None
        assert entry.detected_at is not None
        assert entry.snapshot_created_at >= entry.observed_at
        assert entry.observed_at >= entry.detected_at
        assert entry.detected_at >= entry.parsed_at
        assert entry.parsed_at >= entry.retrieval_completed_at
        assert entry.retrieval_completed_at >= entry.retrieval_started_at
        assert entry.retrieval_started_at >= entry.signature_received_at
        latency = repository.trades[0].latency_ms
        assert latency["retrieval_started_at"] is not None
        assert latency["parsed_at"] is not None
        assert latency["detected_at"] is not None
        assert latency["signature_to_retrieval_ms"] is not None
        assert latency["ingest_mode"] == "wss"
        assert latency["block_to_wss_ms"] == 1000.0
        assert runtime.started == [
            ("mint", ["account-a", "account-b"], "pool")
        ]
        assert active["mint"]
        assert tasks == active["mint"]

        await cancel_observations(active)
        assert runtime.stopped == ["mint"]

    asyncio.run(scenario())


def test_backfill_ingest_mode_omits_live_wss_latency(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)
    summary = make_summary()
    market_data = FakeMarketData(state={"token_total_supply_ui": Decimal("1000")})

    async def scenario():
        result, repository, _runtime, _tasks, active = await run_process(
            monkeypatch,
            summary=summary,
            market_data=market_data,
            ingest_mode="backfill",
        )
        assert result is True
        latency = repository.trades[0].latency_ms
        assert latency["ingest_mode"] == "backfill"
        assert latency["block_to_wss_ms"] is None
        assert latency["wss_to_rpc_ms"] is None
        assert latency["retrieval_ms"] is not None
        await cancel_observations(active)

    asyncio.run(scenario())


def test_process_signature_falls_back_to_mint_supply(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)
    summary = make_summary(
        post_trade_state={
            "price_sol": Decimal("0.0000001"),
            "liquidity_sol": Decimal("10"),
        }
    )
    market_data = FakeMarketData(
        state={},
        metadata={"decimals": 6, "supply": 1_000_000_000 * 10**6},
    )

    async def scenario():
        _, repository, runtime, _, active = await run_process(
            monkeypatch, summary=summary, market_data=market_data
        )
        assert runtime.onchain.calls == ["mint"]
        assert repository.entries[0].market_cap_sol_at_entry == Decimal(
            "100.0"
        )
        await cancel_observations(active)

    asyncio.run(scenario())


def test_process_signature_converts_non_wsol_quote(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)
    summary = make_summary(
        post_trade_state={
            "price_quote": Decimal("0.000002"),
            "quote_mint": "quote-mint",
            "quote_reserves": Decimal("2"),
            "base_reserves": Decimal("1000000"),
        }
    )
    market_data = FakeMarketData(
        state={"token_total_supply_ui": Decimal("1000000000")}
    )

    async def scenario():
        _, repository, runtime, _, active = await run_process(
            monkeypatch, summary=summary, market_data=market_data
        )
        entry = repository.entries[0]
        assert runtime.quote_calls == ["quote-mint"]
        assert entry.market_cap_sol_at_entry == Decimal("1600000")
        assert entry.liquidity_sol_at_entry == Decimal("3200")
        await cancel_observations(active)

    asyncio.run(scenario())


def test_process_signature_applies_virtual_quote_reserves(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)
    summary = make_summary(
        post_trade_state={
            "price_quote": Decimal("0.000002"),
            "quote_mint": "quote-mint",
            "quote_reserves": Decimal("2"),
            "base_reserves": Decimal("1000000"),
        }
    )
    market_data = FakeMarketData(
        state={
            "token_total_supply_ui": Decimal("1000000000"),
            "virtual_quote_reserves_ui": Decimal("1"),
        }
    )

    async def scenario():
        _, repository, _, _, active = await run_process(
            monkeypatch, summary=summary, market_data=market_data
        )
        entry = repository.entries[0]
        assert entry.market_cap_sol_at_entry == Decimal("2400000")
        assert entry.liquidity_sol_at_entry == Decimal("4800")
        await cancel_observations(active)

    asyncio.run(scenario())


def test_process_signature_skips_trade_without_sol_settlement(
    monkeypatch, caplog
):
    reset_metrics()
    set_wallet_labels(("wallet",))
    summary = make_summary(gross_sol=0.0, net_sol=0.0)

    async def scenario():
        result, repository, _, _, _ = await run_process(
            monkeypatch, summary=summary
        )
        assert result is True
        assert repository.trades == []

    with caplog.at_level("WARNING"):
        asyncio.run(scenario())

    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "trade_skipped"
    )
    assert record.fields["wallet"] == "wallet_1"
    assert record.fields["mint"] == "mint"
    assert record.fields["signature"] == "sig"
    assert record.fields["reason"] == "no_sol_settlement"
    assert snapshot()["trades_skipped{reason=no_sol_settlement}"] == 1


def test_process_signature_sell_delegates_to_sell_handler(monkeypatch):
    calls = []

    async def fake_sell(mint, market_data, active_observations):
        calls.append((mint, market_data, active_observations))

    monkeypatch.setattr(pumpfun, "handle_sell_observation", fake_sell)

    async def scenario():
        result, repository, market_data, _, active = await run_process(
            monkeypatch, summary=make_summary(side="sell")
        )
        assert result is True
        assert repository.entries == []
        assert market_data.started == []
        assert calls == [("mint", market_data, active)]

    asyncio.run(scenario())


def test_process_signature_stops_tracking_when_entry_fails(monkeypatch):
    summary = make_summary(
        post_trade_state={
            "price_sol": Decimal("0.0000001"),
            "liquidity_sol": Decimal("10"),
        }
    )
    market_data = FakeMarketData(fail_state=True)

    async def scenario():
        with pytest.raises(RuntimeError, match="state unavailable"):
            await run_process(
                monkeypatch, summary=summary, market_data=market_data
            )
        assert market_data.stopped == ["mint"]

    asyncio.run(scenario())


def test_backfill_schedules_only_unscheduled_signatures(monkeypatch):
    processed: list[str] = []
    calls = {"count": 0}

    async def fake_recent_signatures(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] > 1:
            raise asyncio.CancelledError
        return [
            {"signature": "a"},
            {"signature": "b"},
            {"signature": "c"},
        ]

    class Repository(FakeRepository):
        def has_trade(self, signature, wallet=None):
            return signature == "b"

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "SIGNATURE_BACKFILL_SECONDS", 0)

    async def scenario():
        async def process(event):
            processed.append(event.signature)
            return True

        ingest = SignatureIngestQueue(process, maxsize=16, worker_count=1)
        ingest.scheduled_signatures.add("c")
        await ingest.start()
        with pytest.raises(asyncio.CancelledError):
            await pumpfun.backfill_signatures(
                http_client=object(),
                repository=Repository(),
                ingest=ingest,
                wallets=("wallet",),
            )
        await ingest.queue.join()
        await ingest.stop()
        return ingest

    ingest = asyncio.run(scenario())

    assert processed == ["a"]
    assert ingest.scheduled_signatures == {"c"}


def test_process_signature_tries_multiple_wallets(monkeypatch):
    async def fake_observe(entry, repository, collect_state):
        await asyncio.sleep(3600)

    monkeypatch.setattr(pumpfun, "observe_entry", fake_observe)
    transaction = make_transaction()
    summary = make_summary(wallet="wallet-b")
    seen: list[str] = []

    async def fake_get_transaction(signature, client):
        return transaction, 1

    def fake_summary(transaction, wallet_address, signature=None):
        seen.append(wallet_address)
        return None if wallet_address == "wallet-a" else summary

    monkeypatch.setattr(
        pumpfun, "get_transaction_with_retries", fake_get_transaction
    )
    monkeypatch.setattr(pumpfun, "get_trade_summary", fake_summary)
    repository = FakeRepository()
    market_data = FakeMarketData()

    async def scenario():
        active: dict[str, set[asyncio.Task]] = {}
        result = await pumpfun.process_signature(
            "sig",
            0.0,
            0.0,
            http_client=object(),
            repository=repository,
            market_data=market_data,
            observation_tasks=set(),
            active_observations=active,
            rpc_slots=asyncio.Semaphore(1),
            wallet_addresses=("wallet-a", "wallet-b"),
        )
        assert result is True
        assert seen == ["wallet-a", "wallet-b"]
        assert repository.trades[0].wallet == "wallet-b"
        await cancel_observations(active)

    asyncio.run(scenario())


def test_backfill_queries_each_wallet(monkeypatch):
    calls: list[str] = []
    processed: list[tuple[str, str, str]] = []
    pass_number = {"value": 0}

    async def fake_recent_signatures(wallet_address, client, *, limit=50):
        calls.append(wallet_address)
        pass_number["value"] += 1
        if pass_number["value"] > 2:
            raise asyncio.CancelledError
        return [{"signature": f"sig-{wallet_address}"}]

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "SIGNATURE_BACKFILL_SECONDS", 0)

    async def scenario():
        async def process(event):
            processed.append(
                (event.signature, event.wallet, event.ingest_mode)
            )
            return True

        ingest = SignatureIngestQueue(process, maxsize=16, worker_count=1)
        await ingest.start()
        with pytest.raises(asyncio.CancelledError):
            await pumpfun.backfill_signatures(
                http_client=object(),
                repository=FakeRepository(),
                ingest=ingest,
                wallets=("wallet-a", "wallet-b"),
            )
        await ingest.queue.join()
        await ingest.stop()

    asyncio.run(scenario())

    assert calls == ["wallet-a", "wallet-b", "wallet-b"]
    assert processed == [
        ("sig-wallet-a", "wallet-a", "backfill"),
        ("sig-wallet-b", "wallet-b", "backfill"),
    ]


def test_backfill_cycle_respects_budget_and_rotates(monkeypatch):
    signatures = {
        "wallet-a": ["a1", "a2"],
        "wallet-b": ["b1", "b2"],
        "wallet-c": ["c1", "c2"],
    }
    calls: list[tuple[str, int]] = []
    processed: list[str] = []
    completed: set[str] = set()

    async def fake_recent_signatures(wallet_address, client, *, limit=50):
        calls.append((wallet_address, limit))
        return [{"signature": value} for value in signatures[wallet_address]]

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "SIGNATURE_BACKFILL_LIMIT", 2)

    class Repository(FakeRepository):
        def has_trade(self, signature, wallet=None):
            return signature in completed

    async def scenario():
        async def process(event):
            processed.append(event.signature)
            completed.add(event.signature)
            return True

        ingest = SignatureIngestQueue(process, maxsize=16, worker_count=1)
        await ingest.start()
        repository = Repository()

        async def run_cycle(start_index: int) -> int:
            next_index = await pumpfun.backfill_cycle(
                http_client=object(),
                repository=repository,
                ingest=ingest,
                wallets=("wallet-a", "wallet-b", "wallet-c"),
                start_index=start_index,
                max_per_cycle=3,
            )
            await ingest.queue.join()
            return next_index

        first_next = await run_cycle(0)
        first_processed = list(processed)
        calls.clear()
        processed.clear()
        second_next = await run_cycle(first_next)
        second_processed = list(processed)
        await ingest.stop()
        return first_next, first_processed, second_next, second_processed

    (
        first_next,
        first_processed,
        second_next,
        second_processed,
    ) = asyncio.run(scenario())

    assert first_next == 1
    assert first_processed == ["a2", "a1", "b2"]
    assert calls == [("wallet-b", 2), ("wallet-c", 2)]
    assert second_next == 2
    assert second_processed == ["b1", "c2", "c1"]


def test_backfill_cycle_skips_work_during_rpc_cooldown(monkeypatch):
    calls: list[str] = []

    async def fake_recent_signatures(wallet_address, client, *, limit=50):
        calls.append(wallet_address)
        return [{"signature": "sig"}]

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 1.0)

    async def scenario():
        async def process(event):
            return True

        ingest = SignatureIngestQueue(process, maxsize=4, worker_count=1)
        next_index = await pumpfun.backfill_cycle(
            http_client=object(),
            repository=FakeRepository(),
            ingest=ingest,
            wallets=("wallet-a", "wallet-b"),
            start_index=0,
            max_per_cycle=10,
        )
        return next_index, ingest.depth

    next_index, depth = asyncio.run(scenario())

    assert next_index == 1
    assert calls == []
    assert depth == 0


def test_backfill_initial_rotates_once_per_wallet_and_respects_cooldown(
    monkeypatch,
):
    calls = []

    async def fake_cycle(**kwargs):
        calls.append(
            (
                kwargs["start_index"],
                kwargs["wallets"],
                kwargs["max_per_cycle"],
            )
        )
        return (kwargs["start_index"] + 1) % len(kwargs["wallets"])

    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 0.0)
    monkeypatch.setattr(pumpfun, "backfill_cycle", fake_cycle)

    asyncio.run(
        pumpfun.backfill_initial(
            http_client=object(),
            repository=object(),
            ingest=object(),
            wallets=("wallet-a", "wallet-b"),
            max_per_cycle=2,
        )
    )

    assert calls == [
        (0, ("wallet-a", "wallet-b"), 2),
        (1, ("wallet-a", "wallet-b"), 2),
    ]

    calls.clear()
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 5.0)
    asyncio.run(
        pumpfun.backfill_initial(
            http_client=object(),
            repository=object(),
            ingest=object(),
            wallets=("wallet-a",),
        )
    )
    assert calls == []


def test_backfill_cycle_records_telemetry(tmp_path, monkeypatch):
    from app.database.repositories import TradeRepository

    repository = TradeRepository(str(tmp_path / "collector.db"))
    repository.mark_signature_seen("seen-1", ("wallet-a",))

    async def fake_recent_signatures(wallet_address, client, *, limit=50):
        return [
            {"signature": "new-1"},
            {"signature": "seen-1"},
            {"signature": None},
        ]

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 0.0)
    monkeypatch.setattr(pumpfun, "SIGNATURE_BACKFILL_LIMIT", 5)

    async def scenario():
        async def process(event):
            return True

        ingest = SignatureIngestQueue(process, maxsize=4, worker_count=1)
        await ingest.start()
        next_index = await pumpfun.backfill_cycle(
            http_client=object(),
            repository=repository,
            ingest=ingest,
            wallets=("wallet-a",),
            start_index=0,
            max_per_cycle=10,
            mode="initial",
        )
        await ingest.queue.join()
        await ingest.stop()
        return next_index

    assert asyncio.run(scenario()) == 0
    cycles = repository.get_backfill_cycles()
    assert len(cycles) == 1
    cycle = cycles[0]
    assert cycle["mode"] == "initial"
    assert cycle["status"] == "ok"
    assert cycle["wallets_checked"] == 1
    assert cycle["signatures_scheduled"] == 1
    assert cycle["signatures_seen"] == 1
    assert cycle["signatures_invalid"] == 1
    assert cycle["signatures_blocked"] == 0
    assert cycle["deferred_queue_full"] is False
    assert cycle["cooldown_stopped"] is False
    assert cycle["next_index"] == 0
