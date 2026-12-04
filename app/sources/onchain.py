from __future__ import annotations

import asyncio
import base64
import struct
from decimal import Decimal
from typing import Any

import httpx

from app.config import PUMP_PROGRAM_ID, SOLANA_RPC_URL

LAMPORTS_PER_SOL = Decimal("1000000000")
PUMP_BONDING_CURVE_MIN_SIZE = 49


def decode_bonding_curve(data: bytes) -> dict[str, Any] | None:
    """Decode the Pump.fun bonding-curve account layout from raw bytes."""
    if len(data) < PUMP_BONDING_CURVE_MIN_SIZE:
        return None
    try:
        values = struct.unpack_from("<QQQQQ?", data, 8)
    except struct.error:
        return None
    virtual_token, virtual_sol, real_token, real_sol, supply, complete = values
    return {
        "virtual_token_reserves": virtual_token,
        "virtual_sol_reserves": virtual_sol,
        "real_token_reserves": real_token,
        "real_sol_reserves": real_sol,
        "token_total_supply": supply,
        "bonding_curve_complete": complete,
        "liquidity_sol": Decimal(virtual_sol) / LAMPORTS_PER_SOL * 2,
        "price_sol": (
            Decimal(virtual_sol) / Decimal(virtual_token)
            if virtual_token
            else None
        ),
    }


class OnChainTokenStateSource:
    def __init__(self):
        self._selected_accounts: dict[str, str] = {}

    async def _get_account(
        self, address: str, client: httpx.AsyncClient
    ) -> dict[str, Any] | None:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [
                address,
                {"encoding": "base64", "commitment": "confirmed"},
            ],
        }
        response = await client.post(SOLANA_RPC_URL, json=payload, timeout=10.0)
        response.raise_for_status()
        return response.json().get("result", {}).get("value")

    async def get_state(
        self,
        mint: str,
        client: httpx.AsyncClient,
        account_candidates: list[str] | None = None,
    ) -> dict[str, Any] | None:
        async def inspect(address: str):
            try:
                return address, await self._get_account(address, client)
            except (httpx.HTTPError, ValueError):
                return address, None

        selected = self._selected_accounts.get(mint)
        addresses = [selected] if selected else (account_candidates or [])
        results = await asyncio.gather(*(inspect(address) for address in addresses))
        for address, account in results:
            if not account or account.get("owner") != PUMP_PROGRAM_ID:
                continue
            encoded = (account.get("data") or [None])[0]
            if not encoded:
                continue
            state = decode_bonding_curve(base64.b64decode(encoded))
            if state is not None and state["liquidity_sol"] <= Decimal("1000000"):
                state["source"] = "solana"
                state["raw_reference"] = {
                    "bonding_curve_account": address,
                    "mint": mint,
                }
                self._selected_accounts[mint] = address
                return state
        return None