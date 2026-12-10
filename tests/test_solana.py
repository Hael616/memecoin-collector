import asyncio

import pytest

from app.sources import solana
from app.sources.solana import get_transaction, get_transaction_with_retries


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


def test_get_transaction_returns_none_and_logs_rpc_error(capsys):
    client = FakeClient(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32015, "message": "unsupported version"},
        }
    )

    result = asyncio.run(get_transaction("sig", client))

    assert result is None
    assert "RPC error" in capsys.readouterr().out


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
    solana._rpc_cooldown_until = 0.0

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
    solana._rpc_cooldown_until = 0.0
