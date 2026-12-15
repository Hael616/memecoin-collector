import asyncio

import httpx

from app.config import RPC_RATE_LIMIT_COOLDOWN_SECONDS, SOLANA_RPC_URL
from app.observability import get_logger, increment, wallet_label

log = get_logger(__name__)

_rpc_cooldown_until = 0.0
_rpc_429_reported = False


async def _respect_rpc_cooldown() -> None:
    global _rpc_429_reported
    delay = _rpc_cooldown_until - asyncio.get_running_loop().time()
    if delay > 0:
        await asyncio.sleep(delay)
    _rpc_429_reported = False


def _set_rpc_cooldown() -> None:
    global _rpc_cooldown_until
    _rpc_cooldown_until = max(
        _rpc_cooldown_until,
        asyncio.get_running_loop().time() + RPC_RATE_LIMIT_COOLDOWN_SECONDS,
    )


def rpc_cooldown_remaining() -> float:
    """Seconds until the shared RPC cooldown expires (0 when usable)."""
    return max(0.0, _rpc_cooldown_until - asyncio.get_running_loop().time())


async def get_transaction(signature: str, client: httpx.AsyncClient):
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getTransaction",
        "params": [
            signature,
            {
                "encoding": "jsonParsed",
                "commitment": "confirmed",
                "maxSupportedTransactionVersion": 1,
            },
        ],
    }

    try:
        await _respect_rpc_cooldown()
        response = await client.post(SOLANA_RPC_URL, json=payload, timeout=10.0)
        response.raise_for_status()
        data = response.json()
        if data.get("error") is not None:
            increment("rpc_errors", stage="get_transaction", reason="rpc_error")
            log.warning(
                "rpc_error",
                signature=signature,
                stage="get_transaction",
                reason="rpc_error",
                error=str(data["error"])[:200],
            )
            return None
        return data.get("result")
    except httpx.TimeoutException:
        increment("rpc_errors", stage="get_transaction", reason="timeout")
        log.warning(
            "rpc_error",
            signature=signature,
            stage="get_transaction",
            reason="timeout",
        )
        return None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            _set_rpc_cooldown()
            global _rpc_429_reported
            increment(
                "rate_limit_cooldowns",
                stage="get_transaction",
            )
            if not _rpc_429_reported:
                log.warning(
                    "rpc_rate_limited",
                    stage="get_transaction",
                    reason="rate_limited",
                    cooldown_seconds=RPC_RATE_LIMIT_COOLDOWN_SECONDS,
                )
                _rpc_429_reported = True
        else:
            increment("rpc_errors", stage="get_transaction", reason="http_error")
            log.warning(
                "rpc_error",
                signature=signature,
                stage="get_transaction",
                reason="http_error",
                error=str(exc),
            )
        return None
    except httpx.HTTPError as exc:
        increment("rpc_errors", stage="get_transaction", reason="request_error")
        log.warning(
            "rpc_error",
            signature=signature,
            stage="get_transaction",
            reason="request_error",
            error=str(exc),
        )
        return None


async def get_transaction_with_retries(
    signature: str,
    client: httpx.AsyncClient,
    *,
    attempts: int = 6,
) -> tuple[dict | None, int]:
    """Retry delayed transaction availability without blocking the WSS loop.

    A 429 sets a shared cooldown. Retrying inside it only burns attempts and
    deepens the throttle, so stop and let the caller defer the signature to a
    later backfill cycle.
    """
    for attempt in range(attempts):
        if rpc_cooldown_remaining() > 0:
            return None, attempt
        transaction = await get_transaction(signature, client)
        if transaction is not None:
            return transaction, attempt + 1
        if rpc_cooldown_remaining() > 0:
            return None, attempt + 1
        if attempt < attempts - 1:
            increment("rpc_retries")
            await asyncio.sleep(min(2**attempt, 16))
    return None, attempts


async def get_recent_signatures(
    wallet_address: str,
    client: httpx.AsyncClient,
    *,
    limit: int = 50,
) -> list[dict]:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "getSignaturesForAddress",
        "params": [
            wallet_address,
            {"commitment": "confirmed", "limit": limit},
        ],
    }
    try:
        await _respect_rpc_cooldown()
        response = await client.post(SOLANA_RPC_URL, json=payload, timeout=10.0)
        response.raise_for_status()
        result = response.json().get("result")
        return result if isinstance(result, list) else []
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 429:
            _set_rpc_cooldown()
            increment(
                "rate_limit_cooldowns",
                stage="get_recent_signatures",
            )
            log.warning(
                "rpc_rate_limited",
                wallet=wallet_label(wallet_address),
                stage="get_recent_signatures",
                reason="rate_limited",
                cooldown_seconds=RPC_RATE_LIMIT_COOLDOWN_SECONDS,
            )
        else:
            increment(
                "rpc_errors",
                stage="get_recent_signatures",
                reason="http_error",
            )
            log.warning(
                "rpc_error",
                wallet=wallet_label(wallet_address),
                stage="get_recent_signatures",
                reason="http_error",
                error=str(exc),
            )
        return []
    except (httpx.TimeoutException, httpx.HTTPError) as exc:
        increment(
            "rpc_errors",
            stage="get_recent_signatures",
            reason="request_error",
        )
        log.warning(
            "rpc_error",
            wallet=wallet_label(wallet_address),
            stage="get_recent_signatures",
            reason="request_error",
            error=str(exc),
        )
        return []
