import asyncio
import time

from app.sources import ingest, pumpfun
from app.sources.ingest import SignatureEvent, SignatureIngestQueue


def _run_queue(process_result, monkeypatch, *, cooldown, retry_seconds=300.0):
    monkeypatch.setattr(ingest, "rpc_cooldown_remaining", lambda: cooldown)
    monkeypatch.setattr(ingest, "FAILED_SIGNATURE_RETRY_SECONDS", retry_seconds)

    async def scenario():
        async def process(_event):
            return process_result

        queue = SignatureIngestQueue(process, maxsize=4, worker_count=1)
        await queue.start()
        assert queue.enqueue(
            SignatureEvent("sig", time.time(), time.monotonic())
        )
        await queue.queue.join()
        await queue.stop()
        return queue

    return asyncio.run(scenario())


def test_rate_limited_signature_requeues_after_cooldown(monkeypatch):
    before = time.monotonic()
    queue = _run_queue(False, monkeypatch, cooldown=27.5)

    assert "sig" not in queue.scheduled_signatures
    assert before + 26 <= queue.failed_signatures["sig"] <= time.monotonic() + 29


def test_generic_failure_uses_long_backoff(monkeypatch):
    before = time.monotonic()
    queue = _run_queue(False, monkeypatch, cooldown=0.0)

    assert "sig" not in queue.scheduled_signatures
    assert (
        before + 299 <= queue.failed_signatures["sig"] <= time.monotonic() + 301
    )


def test_resolved_signature_is_not_requeued(monkeypatch):
    queue = _run_queue(True, monkeypatch, cooldown=0.0)

    assert "sig" not in queue.scheduled_signatures
    assert queue.failed_signatures == {}


class FakeMarketData:
    def __init__(self):
        self.stopped: list[str] = []

    async def stop_tracking(self, mint: str) -> None:
        self.stopped.append(mint)


def test_sell_keeps_observation_running_when_enabled():
    async def scenario():
        market = FakeMarketData()
        task = asyncio.create_task(asyncio.sleep(3600))
        active = {"mint": {task}}

        await pumpfun.handle_sell_observation(
            "mint", market, active, observe_after_sell=True
        )

        assert active["mint"] == {task}
        assert not task.done()
        assert market.stopped == []

        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_sell_stops_observation_when_disabled():
    async def scenario():
        market = FakeMarketData()
        task = asyncio.create_task(asyncio.sleep(3600))
        active = {"mint": {task}}

        await pumpfun.handle_sell_observation(
            "mint", market, active, observe_after_sell=False
        )
        await asyncio.gather(task, return_exceptions=True)

        assert "mint" not in active
        assert task.cancelled()
        assert market.stopped == ["mint"]

    asyncio.run(scenario())
