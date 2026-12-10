from __future__ import annotations

import asyncio
import base64
import struct
from decimal import Decimal
from typing import Any

import httpx

from app.config import PUMP_PROGRAM_ID, SOLANA_RPC_URL

LAMPORTS_PER_SOL = Decimal("1000000000")
PUMP_TOKEN_DECIMALS = 6
PUMP_BONDING_CURVE_MIN_SIZE = 49


def decode_bonding_curve(
    data: bytes, token_decimals: int = PUMP_TOKEN_DECIMALS
) -> dict[str, Any] | None:
    """Decode the Pump.fun bonding-curve account layout from raw bytes."""
    if len(data) < PUMP_BONDING_CURVE_MIN_SIZE:
        return None
    try:
        values = struct.unpack_from("<QQQQQ?", data, 8)
    except struct.error:
        return None
    virtual_token, virtual_sol, real_token, real_sol, supply, complete = values

    token_scale = Decimal(10) ** token_decimals
    sol_reserves = Decimal(virtual_sol) / LAMPORTS_PER_SOL
    token_reserves = Decimal(virtual_token) / token_scale
    total_supply = Decimal(supply) / token_scale
    price_sol = sol_reserves / token_reserves if token_reserves else None

    return {
        "virtual_token_reserves": virtual_token,
        "virtual_sol_reserves": virtual_sol,
        "real_token_reserves": real_token,
        "real_sol_reserves": real_sol,
        "token_total_supply": supply,
        "token_total_supply_ui": total_supply,
        "token_decimals": token_decimals,
        "bonding_curve_complete": complete,
        "liquidity_sol": sol_reserves * 2,
        "price_sol": price_sol,
        "market_cap_sol": total_supply * price_sol if price_sol is not None else None,
    }


class OnChainTokenStateSource:
    def __init__(self):
        self._selected_accounts: dict[str, str] = {}
        self._mint_metadata: dict[str, dict[str, int]] = {}

    async def _get_account(
        self, address: str, client: httpx.AsyncClient, *, encoding: str = "base64"
    ) -> dict[str, Any] | None:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [
                address,
                {"encoding": encoding, "commitment": "confirmed"},
            ],
        }
        response = await client.post(SOLANA_RPC_URL, json=payload, timeout=10.0)
        response.raise_for_status()
        return response.json().get("result", {}).get("value")

    async def get_mint_metadata(
        self, mint: str, client: httpx.AsyncClient
    ) -> dict[str, int] | None:
        cached = self._mint_metadata.get(mint)
        if cached is not None:
            return cached

        try:
            account = await self._get_account(mint, client, encoding="jsonParsed")
        except (httpx.HTTPError, ValueError):
            return None

        parsed = (account or {}).get("data", {}).get("parsed") or {}
        info = parsed.get("info") or {}
        try:
            metadata = {
                "decimals": int(info["decimals"]),
                "supply": int(info["supply"]),
            }
        except (KeyError, TypeError, ValueError):
            return None

        self._mint_metadata[mint] = metadata
        return metadata

    def forget(self, mint: str) -> None:
        self._selected_accounts.pop(mint, None)
        self._mint_metadata.pop(mint, None)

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

        metadata = await self.get_mint_metadata(mint, client)
        token_decimals = (
            metadata["decimals"] if metadata is not None else PUMP_TOKEN_DECIMALS
        )

        selected = self._selected_accounts.get(mint)
        addresses = [selected] if selected else (account_candidates or [])
        results = await asyncio.gather(*(inspect(address) for address in addresses))
        for address, account in results:
            if not account or account.get("owner") != PUMP_PROGRAM_ID:
                continue
            encoded = (account.get("data") or [None])[0]
            if not encoded:
                continue
            state = decode_bonding_curve(
                base64.b64decode(encoded), token_decimals=token_decimals
            )
            # Closed or unrelated accounts decode as all-zero reserves; they
            # must not be cached as the curve or they mask the real price.
            if (
                state is None
                or state["virtual_token_reserves"] == 0
                or state["virtual_sol_reserves"] == 0
            ):
                continue
            # Mint supply is authoritative and survives curve migration, while
            # the curve account's copy can be zeroed.
            if metadata is not None:
                total_supply_ui = Decimal(metadata["supply"]) / (
                    Decimal(10) ** token_decimals
                )
                state["token_total_supply"] = metadata["supply"]
                state["token_total_supply_ui"] = total_supply_ui
                if state.get("price_sol") is not None:
                    state["market_cap_sol"] = total_supply_ui * state["price_sol"]
            if state["liquidity_sol"] <= Decimal("1000000"):
                state["source"] = "solana"
                state["raw_reference"] = {
                    "bonding_curve_account": address,
                    "mint": mint,
                }
                self._selected_accounts[mint] = address
                return state
        return None