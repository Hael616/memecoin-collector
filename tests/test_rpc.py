import asyncio
import json
import time

import httpx

from app.observability import reset_metrics, snapshot
from app.sources.pumpfun import subscribe_wallets
from app.sources.rpc import RpcProviderPool, build_providers, connect_websocket


class FakeResponse:
    def __init__(self, payload: dict, *, status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://rpc.test")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                "request failed", request=request, response=response
            )

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self, handlers: dict):
        self.handlers = handlers
        self.calls: list[str] = []

    async def post(self, url, json, timeout):
        self.calls.append(url)
        handler = self.handlers[url]
        if isinstance(handler, BaseException):
            raise handler
        return handler


def providers_for(count: int):
    return build_providers(
        [f"https://rpc-{index}.test" for index in range(1, count + 1)],
        [f"wss://ws-{index}.test" for index in range(1, count + 1)],
    )


def test_request_fails_over_when_primary_errors():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(
        providers, failure_threshold=1, unhealthy_seconds=30
    )
    client = FakeClient(
        {
            "https://rpc-1.test": httpx.ConnectError("primary down"),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}}
            ),
        }
    )

    data = asyncio.run(
        pool.request(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )

    assert data["result"] == {"slot": 1}
    assert providers[0].consecutive_failures == 1
    assert providers[0].unhealthy_until > 0
    assert providers[1].consecutive_failures == 0
    assert (
        snapshot()[
            "provider_failures{provider=provider_1,reason=request_error,stage=test}"
        ]
        == 1
    )

    # The unhealthy primary is skipped for the next request.
    client.calls.clear()
    asyncio.run(
        pool.request(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )
    assert client.calls == ["https://rpc-2.test"]


def test_primary_timeout_fails_over_to_secondary():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)
    client = FakeClient(
        {
            "https://rpc-1.test": httpx.ReadTimeout("slow"),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 2}}
            ),
        }
    )

    data = asyncio.run(
        pool.request(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )

    assert data["result"] == {"slot": 2}
    assert (
        snapshot()[
            "provider_failures{provider=provider_1,reason=timeout,stage=test}"
        ]
        == 1
    )


def test_rate_limit_fails_over_and_cools_down_only_primary():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, cooldown_seconds=30)
    client = FakeClient(
        {
            "https://rpc-1.test": FakeResponse({}, status_code=429),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 3}}
            ),
        }
    )

    data = asyncio.run(
        pool.request(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )

    assert data["result"] == {"slot": 3}
    assert providers[0].cooldown_until > 0
    assert pool.cooldown_remaining() == 0.0
    assert snapshot()["rate_limit_cooldowns{stage=test}"] == 1
    assert (
        snapshot()["provider_rate_limits{provider=provider_1,stage=test}"]
        == 1
    )


def test_single_provider_rate_limit_sets_cooldown_remaining():
    reset_metrics()
    providers = providers_for(1)
    pool = RpcProviderPool(providers, cooldown_seconds=30)
    client = FakeClient(
        {"https://rpc-1.test": FakeResponse({}, status_code=429)}
    )

    data = asyncio.run(
        pool.request(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )

    assert data is None
    assert pool.cooldown_remaining() > 0
    assert snapshot()["rpc_unavailable{stage=test}"] == 1


def test_provider_budget_exhaustion_fails_over():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(
        providers, budget_requests=1, budget_window_seconds=60
    )
    # Provider 1 already spent its request budget in this window.
    providers[0].request_times.append(time.monotonic())
    client = FakeClient(
        {
            "https://rpc-1.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}}
            ),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 2}}
            ),
        }
    )
    payload = {"jsonrpc": "2.0", "id": 1, "method": "getSlot"}

    data = asyncio.run(pool.request(client, payload, stage="test"))

    assert data["result"] == {"slot": 2}
    assert client.calls == ["https://rpc-2.test"]
    assert providers[0].cooldown_until > 0
    assert (
        snapshot()["provider_budget_exhausted{provider=provider_1}"] == 1
    )


def test_single_provider_budget_exhaustion_sets_cooldown():
    reset_metrics()
    providers = providers_for(1)
    pool = RpcProviderPool(
        providers, budget_requests=1, budget_window_seconds=60
    )
    client = FakeClient(
        {
            "https://rpc-1.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}}
            )
        }
    )
    payload = {"jsonrpc": "2.0", "id": 1, "method": "getSlot"}

    first = asyncio.run(pool.request(client, payload, stage="test"))
    second = asyncio.run(pool.request(client, payload, stage="test"))

    assert first["result"] == {"slot": 1}
    assert second is None
    assert pool.cooldown_remaining() > 0
    assert (
        snapshot()["provider_budget_exhausted{provider=provider_1}"] == 1
    )


def test_health_check_restores_unhealthy_provider_and_skips_healthy():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)
    failing_client = FakeClient(
        {
            "https://rpc-1.test": httpx.ConnectError("down"),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": {"slot": 1}}
            ),
        }
    )
    asyncio.run(
        pool.request(
            failing_client,
            {"jsonrpc": "2.0", "id": 1, "method": "getSlot"},
            stage="test",
        )
    )
    assert providers[0].consecutive_failures == 1

    healthy_client = FakeClient(
        {
            "https://rpc-1.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": "ok"}
            ),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": "ok"}
            ),
        }
    )
    results = asyncio.run(pool.check_health(healthy_client))

    assert results == {"provider_1": True}
    assert healthy_client.calls == ["https://rpc-1.test"]
    assert providers[0].consecutive_failures == 0
    assert providers[0].unhealthy_until == 0.0


def test_failed_health_check_keeps_provider_unhealthy():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)
    providers[0].consecutive_failures = 1
    client = FakeClient(
        {
            "https://rpc-1.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "error": {"message": "down"}}
            ),
            "https://rpc-2.test": FakeResponse(
                {"jsonrpc": "2.0", "id": 1, "result": "ok"}
            ),
        }
    )

    results = asyncio.run(pool.check_health(client))

    assert results == {"provider_1": False}
    assert providers[0].unhealthy_until > 0
    assert snapshot()["rpc_health_failed{provider=provider_1}"] == 1


class FakeWebSocket:
    def __init__(self, url: str):
        self.url = url
        self.sent: list[str] = []
        self.responses: list[str] = []

    async def send(self, message: str):
        self.sent.append(message)

    async def recv(self):
        return self.responses.pop(0)

    async def close(self):
        return None


def test_websocket_connect_fails_over_to_secondary_provider():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)
    attempts: list[str] = []

    async def fake_connect(url, open_timeout=10):
        attempts.append(url)
        if url == "wss://ws-1.test":
            raise TimeoutError("primary ws down")
        return FakeWebSocket(url)

    websocket, provider = asyncio.run(
        connect_websocket(pool, connect=fake_connect)
    )

    assert provider.label == "provider_2"
    assert websocket.url == "wss://ws-2.test"
    assert attempts == ["wss://ws-1.test", "wss://ws-2.test"]
    assert providers[0].consecutive_wss_failures == 1
    assert providers[0].wss_unhealthy_until > 0


def test_subscriptions_resubscribe_on_failover_endpoint():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)

    async def fake_connect(url, open_timeout=10):
        if url == "wss://ws-1.test":
            raise TimeoutError("primary ws down")
        websocket = FakeWebSocket(url)
        websocket.responses = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": 101}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "result": 102}),
        ]
        return websocket

    async def scenario():
        websocket, provider = await connect_websocket(
            pool, connect=fake_connect
        )
        mapping = await subscribe_wallets(
            websocket, ("wallet-a", "wallet-b")
        )
        return websocket, provider, mapping

    websocket, provider, mapping = asyncio.run(scenario())

    assert provider.label == "provider_2"
    assert mapping == {101: "wallet-a", 102: "wallet-b"}
    sent = [json.loads(message) for message in websocket.sent]
    assert [message["method"] for message in sent] == [
        "logsSubscribe",
        "logsSubscribe",
    ]
    assert [message["params"][0]["mentions"] for message in sent] == [
        ["wallet-a"],
        ["wallet-b"],
    ]


def test_all_websocket_providers_failing_raises_connection_error():
    reset_metrics()
    providers = providers_for(2)
    pool = RpcProviderPool(providers, failure_threshold=1)

    async def fake_connect(url, open_timeout=10):
        raise TimeoutError("down")

    try:
        asyncio.run(connect_websocket(pool, connect=fake_connect))
    except ConnectionError:
        pass
    else:
        raise AssertionError("expected ConnectionError")
