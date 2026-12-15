"""Solana RPC provider pool with failover, health checks, and budgets."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
import websockets

from app.config import (
    RPC_PROVIDER_BUDGET_REQUESTS,
    RPC_PROVIDER_BUDGET_WINDOW_SECONDS,
    RPC_PROVIDER_FAILURE_THRESHOLD,
    RPC_PROVIDER_UNHEALTHY_SECONDS,
    RPC_RATE_LIMIT_COOLDOWN_SECONDS,
    SOLANA_RPC_URLS,
    SOLANA_WSS_URLS,
)
from app.observability import get_logger, increment

log = get_logger(__name__)


@dataclass
class RpcProvider:
    http_url: str
    wss_url: str | None
    label: str
    cooldown_until: float = 0.0
    cooldown_reported: bool = False
    consecutive_failures: int = 0
    unhealthy_until: float = 0.0
    wss_unhealthy_until: float = 0.0
    consecutive_wss_failures: int = 0
    request_times: deque[float] = field(default_factory=deque)

    def available(self, now: float) -> bool:
        return now >= self.cooldown_until and now >= self.unhealthy_until

    def cooldown_remaining(self, now: float) -> float:
        return max(0.0, max(self.cooldown_until, self.unhealthy_until) - now)

    def wss_available(self, now: float) -> bool:
        return bool(self.wss_url) and now >= self.wss_unhealthy_until

    def reset(self) -> None:
        self.cooldown_until = 0.0
        self.cooldown_reported = False
        self.consecutive_failures = 0
        self.unhealthy_until = 0.0
        self.wss_unhealthy_until = 0.0
        self.consecutive_wss_failures = 0
        self.request_times.clear()


def build_providers(
    http_urls: Sequence[str], wss_urls: Sequence[str]
) -> list[RpcProvider]:
    count = max(len(http_urls), len(wss_urls))
    providers: list[RpcProvider] = []
    for index in range(count):
        http_url = http_urls[index % len(http_urls)] if http_urls else ""
        wss_url = wss_urls[index % len(wss_urls)] if wss_urls else None
        providers.append(
            RpcProvider(
                http_url=http_url,
                wss_url=wss_url,
                label=f"provider_{index + 1}",
            )
        )
    return providers


DEFAULT_PROVIDERS = build_providers(SOLANA_RPC_URLS, SOLANA_WSS_URLS)


class RpcProviderPool:
    def __init__(
        self,
        providers: Sequence[RpcProvider],
        *,
        cooldown_seconds: float = RPC_RATE_LIMIT_COOLDOWN_SECONDS,
        failure_threshold: int = RPC_PROVIDER_FAILURE_THRESHOLD,
        unhealthy_seconds: float = RPC_PROVIDER_UNHEALTHY_SECONDS,
        budget_requests: int = RPC_PROVIDER_BUDGET_REQUESTS,
        budget_window_seconds: float = RPC_PROVIDER_BUDGET_WINDOW_SECONDS,
    ):
        self.providers = list(providers)
        self.cooldown_seconds = cooldown_seconds
        self.failure_threshold = max(1, failure_threshold)
        self.unhealthy_seconds = unhealthy_seconds
        self.budget_requests = max(0, budget_requests)
        self.budget_window_seconds = budget_window_seconds
        self._cursor = 0

    def reset(self) -> None:
        for provider in self.providers:
            provider.reset()
        self._cursor = 0

    def cooldown_remaining(self) -> float:
        now = time.monotonic()
        if any(provider.available(now) for provider in self.providers):
            return 0.0
        if not self.providers:
            return 0.0
        return min(
            provider.cooldown_remaining(now) for provider in self.providers
        )

    def _budget_exhausted(self, provider: RpcProvider, now: float) -> bool:
        if self.budget_requests <= 0:
            return False
        cutoff = now - self.budget_window_seconds
        while provider.request_times and provider.request_times[0] <= cutoff:
            provider.request_times.popleft()
        return len(provider.request_times) >= self.budget_requests

    def _select(self, tried: set[str]) -> RpcProvider | None:
        now = time.monotonic()
        count = len(self.providers)
        if count == 0:
            return None
        for offset in range(count):
            index = (self._cursor + offset) % count
            provider = self.providers[index]
            if provider.label in tried:
                continue
            if not provider.available(now):
                continue
            if provider.cooldown_until and now >= provider.cooldown_until:
                provider.cooldown_until = 0.0
                provider.cooldown_reported = False
            if provider.unhealthy_until and now >= provider.unhealthy_until:
                provider.unhealthy_until = 0.0
            if self._budget_exhausted(provider, now):
                if provider.cooldown_until <= now:
                    provider.cooldown_until = (
                        provider.request_times[0] + self.budget_window_seconds
                    )
                    increment(
                        "provider_budget_exhausted", provider=provider.label
                    )
                    log.warning(
                        "provider_budget_exhausted",
                        provider=provider.label,
                        reason="budget_exhausted",
                        requests=self.budget_requests,
                        window_seconds=self.budget_window_seconds,
                    )
                continue
            self._cursor = (index + 1) % count
            return provider
        return None

    def _mark_success(self, provider: RpcProvider) -> None:
        provider.cooldown_until = 0.0
        provider.cooldown_reported = False
        provider.consecutive_failures = 0
        provider.unhealthy_until = 0.0

    def _mark_rate_limited(
        self,
        provider: RpcProvider,
        *,
        stage: str,
        context: dict[str, Any] | None = None,
    ) -> None:
        now = time.monotonic()
        provider.cooldown_until = max(
            provider.cooldown_until, now + self.cooldown_seconds
        )
        increment("rate_limit_cooldowns", stage=stage)
        increment("provider_rate_limits", provider=provider.label, stage=stage)
        if not provider.cooldown_reported:
            log.warning(
                "rpc_rate_limited",
                provider=provider.label,
                stage=stage,
                reason="rate_limited",
                cooldown_seconds=self.cooldown_seconds,
                **(context or {}),
            )
            provider.cooldown_reported = True

    def _mark_failure(
        self,
        provider: RpcProvider,
        *,
        stage: str,
        reason: str,
        error: str | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        provider.consecutive_failures += 1
        increment("rpc_errors", stage=stage, reason=reason)
        increment(
            "provider_failures",
            provider=provider.label,
            stage=stage,
            reason=reason,
        )
        log.warning(
            "rpc_error",
            provider=provider.label,
            stage=stage,
            reason=reason,
            error=error,
            **(context or {}),
        )
        if provider.consecutive_failures >= self.failure_threshold:
            provider.unhealthy_until = (
                time.monotonic() + self.unhealthy_seconds
            )
            log.warning(
                "provider_unhealthy",
                provider=provider.label,
                reason="failure_threshold",
                failures=provider.consecutive_failures,
                unhealthy_seconds=self.unhealthy_seconds,
            )

    async def request(
        self,
        client: httpx.AsyncClient,
        payload: dict[str, Any],
        *,
        stage: str,
        timeout: float = 10.0,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        tried: set[str] = set()
        while True:
            provider = self._select(tried)
            if provider is None:
                break
            tried.add(provider.label)
            provider.request_times.append(time.monotonic())
            try:
                response = await client.post(
                    provider.http_url, json=payload, timeout=timeout
                )
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 429:
                    self._mark_rate_limited(
                        provider, stage=stage, context=context
                    )
                else:
                    self._mark_failure(
                        provider,
                        stage=stage,
                        reason="http_error",
                        error=str(exc),
                        context=context,
                    )
                continue
            except httpx.TimeoutException:
                self._mark_failure(
                    provider,
                    stage=stage,
                    reason="timeout",
                    context=context,
                )
                continue
            except httpx.HTTPError as exc:
                self._mark_failure(
                    provider,
                    stage=stage,
                    reason="request_error",
                    error=str(exc),
                    context=context,
                )
                continue
            except ValueError as exc:
                self._mark_failure(
                    provider,
                    stage=stage,
                    reason="invalid_response",
                    error=str(exc),
                    context=context,
                )
                continue
            if not isinstance(data, dict):
                self._mark_failure(
                    provider,
                    stage=stage,
                    reason="invalid_response",
                    context=context,
                )
                continue
            self._mark_success(provider)
            return data

        increment("rpc_unavailable", stage=stage)
        log.warning(
            "rpc_unavailable",
            stage=stage,
            reason="no_healthy_provider",
            providers=len(self.providers),
            attempted=len(tried),
            **(context or {}),
        )
        return None

    async def check_health(
        self, client: httpx.AsyncClient, *, timeout: float = 5.0
    ) -> dict[str, bool]:
        results: dict[str, bool] = {}
        now = time.monotonic()
        for provider in self.providers:
            if now < provider.cooldown_until:
                continue
            if (
                provider.available(now)
                and provider.consecutive_failures == 0
            ):
                continue
            payload = {"jsonrpc": "2.0", "id": 1, "method": "getHealth"}
            healthy = False
            try:
                response = await client.post(
                    provider.http_url, json=payload, timeout=timeout
                )
                response.raise_for_status()
                data = response.json()
                healthy = isinstance(data, dict) and data.get("result") == "ok"
            except (httpx.HTTPError, ValueError):
                healthy = False
            if healthy:
                self._mark_success(provider)
                log.info("rpc_health_ok", provider=provider.label)
            else:
                provider.consecutive_failures += 1
                provider.unhealthy_until = (
                    time.monotonic() + self.unhealthy_seconds
                )
                increment("rpc_health_failed", provider=provider.label)
                increment(
                    "provider_failures",
                    provider=provider.label,
                    stage="health_check",
                    reason="health_check_failed",
                )
                log.warning(
                    "rpc_health_failed",
                    provider=provider.label,
                    reason="health_check_failed",
                )
            results[provider.label] = healthy
        return results

    def mark_wss_failure(
        self, provider: RpcProvider, *, error: str | None = None
    ) -> None:
        provider.consecutive_wss_failures += 1
        increment(
            "provider_failures",
            provider=provider.label,
            stage="websocket_connect",
            reason="connect_failed",
        )
        log.warning(
            "websocket_connect_failed",
            provider=provider.label,
            reason="connect_failed",
            error=error,
        )
        if provider.consecutive_wss_failures >= self.failure_threshold:
            provider.wss_unhealthy_until = (
                time.monotonic() + self.unhealthy_seconds
            )
            log.warning(
                "provider_wss_unhealthy",
                provider=provider.label,
                reason="failure_threshold",
                failures=provider.consecutive_wss_failures,
                unhealthy_seconds=self.unhealthy_seconds,
            )

    def mark_wss_success(self, provider: RpcProvider) -> None:
        provider.consecutive_wss_failures = 0
        provider.wss_unhealthy_until = 0.0


async def connect_websocket(
    pool: RpcProviderPool,
    *,
    connect: Callable[..., Awaitable[Any]] = websockets.connect,
    open_timeout: float = 10.0,
) -> tuple[Any, RpcProvider]:
    """Connect to the first usable WSS provider, failing over in order."""
    tried_urls: set[str] = set()
    last_error: Exception | None = None
    for provider in pool.providers:
        url = provider.wss_url
        if not url or url in tried_urls:
            continue
        tried_urls.add(url)
        if not provider.wss_available(time.monotonic()):
            continue
        try:
            websocket = await connect(url, open_timeout=open_timeout)
        except (OSError, TimeoutError, websockets.WebSocketException) as error:
            last_error = error
            pool.mark_wss_failure(provider, error=str(error))
            continue
        pool.mark_wss_success(provider)
        return websocket, provider
    raise ConnectionError("all websocket providers failed") from last_error


async def health_check_loop(
    pool: RpcProviderPool,
    client: httpx.AsyncClient,
    interval_seconds: float,
) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        await pool.check_health(client)


rpc_pool = RpcProviderPool(DEFAULT_PROVIDERS)
