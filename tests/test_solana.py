import asyncio

import pytest

from app.observability import reset_metrics, snapshot
from app.sources import solana
from app.sources.rpc import RpcProviderPool, build_providers, rpc_pool
from app.sources.solana import get_transaction, get_transaction_with_retries


@pytest.fixture(autouse=True)
def _reset_rpc_pool():
    rpc_pool.reset()
    yield
    rpc_pool.reset()


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, payload):
        self.payload = payload
        self.sent = None

    async def post(self, url, json, timeout):
        self.sent = json
        return FakeResponse(self.payload)


def test_get_transaction_requests_version_1():
    client = FakeClient({"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}})

    result = asyncio.run(get_transaction("sig", client))

    assert result == {"slot": 1}
    assert client.sent["params"][1]["maxSupportedTransactionVersion"] == 1


def test_get_transaction_returns_none_and_logs_rpc_error(caplog):
    reset_metrics()
    client = FakeClient(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32015, "message": "unsupported version"},
        }
    )

    with caplog.at_level("WARNING"):
        result = asyncio.run(get_transaction("sig", client))

    assert result is None
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "rpc_error"
    )
    assert record.fields["signature"] == "sig"
    assert record.fields["reason"] == "rpc_error"
    assert (
        snapshot()["rpc_errors{reason=rpc_error,stage=get_transaction}"] == 1
    )


def test_retries_defer_without_calling_rpc_during_cooldown(monkeypatch):
    monkeypatch.setattr(solana, "rpc_cooldown_remaining", lambda: 12.0)

    class ExplodingClient:
        async def post(self, url, json, timeout):
            raise AssertionError("must not call the RPC during cooldown")

    transaction, attempts = asyncio.run(
        get_transaction_with_retries("sig", ExplodingClient())
    )

    assert transaction is None
    assert attempts == 0


def test_retries_stop_after_rate_limit_sets_cooldown(monkeypatch):
    reset_metrics()
    rpc_pool.reset()

    class RateLimitedResponse(FakeResponse):
        status_code = 429

        def raise_for_status(self):
            raise solana.httpx.HTTPStatusError(
                "rate limited",
                request=None,
                response=self,
            )

    class Client:
        calls = 0

        async def post(self, url, json, timeout):
            self.calls += 1
            return RateLimitedResponse({})

    client = Client()
    transaction, attempts = asyncio.run(
        get_transaction_with_retries("sig", client, attempts=6)
    )

    assert transaction is None
    assert client.calls == 1
    assert attempts == 1
    assert (
        snapshot()["rate_limit_cooldowns{stage=get_transaction}"] == 1
    )
    rpc_pool.reset()


def test_retries_count_retry_attempts(monkeypatch):
    reset_metrics()
    rpc_pool.reset()

    class Client:
        calls = 0

        async def post(self, url, json, timeout):
            self.calls += 1
            result = {"slot": 1} if self.calls > 1 else None
            return FakeResponse({"jsonrpc": "2.0", "id": 1, "result": result})

    async def fake_sleep(_seconds):
        return None

    monkeypatch.setattr(solana.asyncio, "sleep", fake_sleep)
    transaction, attempts = asyncio.run(
        get_transaction_with_retries("sig", Client(), attempts=3)
    )

    assert transaction == {"slot": 1}
    assert attempts == 2
    assert snapshot()["rpc_retries"] == 1


def test_get_transaction_fails_over_to_secondary_endpoint(monkeypatch):
    reset_metrics()
    providers = build_providers(
        ["https://primary.test", "https://secondary.test"],
        ["wss://primary.test", "wss://secondary.test"],
    )
    pool = RpcProviderPool(providers, failure_threshold=1)
    calls: list[str] = []

    class Client:
        async def post(self, url, json, timeout):
            calls.append(url)
            if url == "https://primary.test":
                raise solana.httpx.ConnectError("primary down")
            return FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}}
            )

    monkeypatch.setattr(solana, "rpc_pool", pool)

    result = asyncio.run(get_transaction("sig", Client()))

    assert result == {"slot": 1}
    assert calls == ["https://primary.test", "https://secondary.test"]
    assert providers[0].consecutive_failures == 1
