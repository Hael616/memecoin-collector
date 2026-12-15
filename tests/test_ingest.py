import asyncio
import time
from datetime import datetime, timezone
from pathlib import Path

from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.trade import Trade
from app.observability import gauges, reset_metrics, set_wallet_labels, snapshot
from app.observation.tracker import observe_entry
from app.sources import ingest, pumpfun
from app.sources.ingest import SignatureEvent, SignatureIngestQueue


def event(
    signature: str, *, mode: str = "wss", wallet: str = ""
) -> SignatureEvent:
    return SignatureEvent(
        signature=signature,
        received_wall_time=time.time(),
        received_monotonic=time.monotonic(),
        ingest_mode=mode,
        wallet=wallet,
    )


def test_queue_processes_events_in_order_and_drains_gauge():
    reset_metrics()
    processed: list[str] = []

    async def scenario():
        async def process(item):
            processed.append(item.signature)
            return True

        queue = SignatureIngestQueue(process, maxsize=4, worker_count=1)
        await queue.start()
        assert queue.enqueue(event("a"))
        assert queue.enqueue(event("b"))
        await queue.queue.join()
        await queue.stop()
        return queue

    queue = asyncio.run(scenario())

    assert processed == ["a", "b"]
    assert queue.depth == 0
    assert queue.scheduled_signatures == set()
    assert gauges()["signature_queue_depth"] == 0
    counters = snapshot()
    assert counters["signature_queue_enqueued{source=wss}"] == 2
    assert counters["signature_queue_dequeued"] == 2


def test_queue_drops_when_full_and_counts_it(caplog):
    reset_metrics()
    set_wallet_labels(("addr-a",))

    async def scenario():
        async def process(item):
            return True

        queue = SignatureIngestQueue(process, maxsize=1, worker_count=1)
        assert queue.enqueue(event("a", wallet="addr-a"))
        with caplog.at_level("WARNING"):
            assert queue.enqueue(event("b", wallet="addr-a")) is False
        return queue

    queue = asyncio.run(scenario())

    assert queue.depth == 1
    assert gauges()["signature_queue_depth"] == 1
    assert snapshot()["signature_queue_enqueued{source=wss}"] == 1
    assert snapshot()["signature_queue_dropped{reason=full}"] == 1
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "signature_queue_dropped"
    )
    assert record.fields["wallet"] == "wallet_1"
    assert record.fields["reason"] == "queue_full"
    assert record.fields["depth"] == 1


def test_queue_suppresses_duplicate_signatures():
    reset_metrics()

    async def scenario():
        async def process(item):
            return True

        queue = SignatureIngestQueue(process, maxsize=2, worker_count=1)
        assert queue.enqueue(event("a")) is True
        assert queue.enqueue(event("a")) is False
        return queue

    queue = asyncio.run(scenario())

    assert queue.depth == 1
    assert snapshot()["signature_queue_enqueued{source=wss}"] == 1
    assert snapshot()["signature_queue_duplicate"] == 1


def test_worker_exception_marks_failed_and_counts(monkeypatch):
    reset_metrics()
    monkeypatch.setattr(ingest, "rpc_cooldown_remaining", lambda: 0.0)

    async def scenario():
        async def process(item):
            raise RuntimeError("boom")

        queue = SignatureIngestQueue(process, maxsize=4, worker_count=1)
        await queue.start()
        assert queue.enqueue(event("bad"))
        await queue.queue.join()
        await queue.stop()
        return queue

    queue = asyncio.run(scenario())

    assert "bad" in queue.failed_signatures
    assert "bad" not in queue.scheduled_signatures
    assert snapshot()["transaction_tasks_failed"] == 1


def test_backfill_defers_when_queue_is_full(monkeypatch):
    reset_metrics()

    async def fake_recent_signatures(*args, **kwargs):
        return [{"signature": "a"}, {"signature": "b"}]

    class Repository:
        def has_seen_signature(self, signature, wallet):
            return False

    monkeypatch.setattr(
        pumpfun, "get_recent_signatures", fake_recent_signatures
    )
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 0.0)

    async def scenario():
        async def process(item):
            return True

        queue = SignatureIngestQueue(process, maxsize=1, worker_count=1)
        next_index = await pumpfun.backfill_cycle(
            http_client=object(),
            repository=Repository(),
            ingest=queue,
            wallets=("wallet-a",),
            start_index=0,
            max_per_cycle=10,
        )
        return next_index, queue.depth

    next_index, depth = asyncio.run(scenario())

    assert next_index == 0
    assert depth == 1
    assert snapshot()["backfill_deferred{reason=queue_full}"] == 1
    assert snapshot()["signature_queue_dropped{reason=full}"] == 1
    assert snapshot()["signatures_received{source=backfill}"] == 1


def test_slow_rpc_does_not_delay_observation_checkpoints(tmp_path: Path):
    reset_metrics()
    repository = TradeRepository(str(tmp_path / "collector.db"))
    now = time.time()
    trade = Trade(
        signature="entry-sig",
        timestamp=int(now),
        wallet="wallet",
        side="buy",
        mint="mint",
        sol_amount=1.0,
        token_amount=100.0,
    )
    repository.save_trade(trade)
    entry = EntrySnapshot.from_trade(
        trade, observed_at=datetime.now(timezone.utc)
    )
    repository.save_entry_snapshot(entry)

    async def scenario():
        async def slow_rpc(item):
            await asyncio.sleep(1.5)
            return True

        queue = SignatureIngestQueue(slow_rpc, maxsize=4, worker_count=1)
        await queue.start()
        assert queue.enqueue(event("slow-sig"))
        await asyncio.sleep(0.05)

        async def collect_state(_entry):
            return {"price_sol": "0.0001", "source": "test"}

        await observe_entry(entry, repository, collect_state, intervals=(1,))
        await queue.queue.join()
        await queue.stop()

    asyncio.run(scenario())

    observations = repository.get_observation_snapshots()
    assert len(observations) == 1
    lateness = (
        observations[0].observed_at - observations[0].target_at
    ).total_seconds()
    assert 0 <= lateness < 0.5
    assert snapshot()["signature_queue_dequeued"] == 1
