import asyncio
import time

from app.sources import pumpfun


def _failed_task() -> asyncio.Task:
    async def scenario():
        return await asyncio.create_task(asyncio.sleep(0, result=False))

    return asyncio.run(scenario())


def test_rate_limited_signature_requeues_after_cooldown(monkeypatch):
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 27.5)
    scheduled = {"sig"}
    failed: dict[str, float] = {}

    before = time.monotonic()
    pumpfun.release_signature(_failed_task(), "sig", scheduled, failed)

    assert "sig" not in scheduled
    assert before + 26 <= failed["sig"] <= time.monotonic() + 29


def test_generic_failure_uses_long_backoff(monkeypatch):
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 0.0)
    monkeypatch.setattr(pumpfun, "FAILED_SIGNATURE_RETRY_SECONDS", 300.0)
    scheduled = {"sig"}
    failed: dict[str, float] = {}

    before = time.monotonic()
    pumpfun.release_signature(_failed_task(), "sig", scheduled, failed)

    assert before + 299 <= failed["sig"] <= time.monotonic() + 301


def test_resolved_signature_is_not_requeued(monkeypatch):
    monkeypatch.setattr(pumpfun, "rpc_cooldown_remaining", lambda: 0.0)
    scheduled = {"sig"}
    failed: dict[str, float] = {}

    async def scenario():
        task = asyncio.create_task(asyncio.sleep(0, result=True))
        await task
        return task

    pumpfun.release_signature(asyncio.run(scenario()), "sig", scheduled, failed)

    assert "sig" not in scheduled
    assert failed == {}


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
