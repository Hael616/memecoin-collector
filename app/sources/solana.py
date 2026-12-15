import asyncio

import httpx

from app.observability import get_logger, increment, wallet_label
from app.sources.rpc import rpc_pool

log = get_logger(__name__)


def rpc_cooldown_remaining() -> float:
    """Seconds until an RPC provider is usable (0 when one is healthy)."""
    return rpc_pool.cooldown_remaining()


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

    data = await rpc_pool.request(
        client,
        payload,
        stage="get_transaction",
        timeout=10.0,
        context={"signature": signature},
    )
    if data is None:
        return None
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
    data = await rpc_pool.request(
        client,
        payload,
        stage="get_recent_signatures",
        timeout=10.0,
        context={"wallet": wallet_label(wallet_address)},
    )
    if data is None:
        return []
    result = data.get("result")
    return result if isinstance(result, list) else []
