from __future__ import annotations

import asyncio
import base64
import struct
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import httpx

from app.config import (
    DEXSCREENER_TOKEN_URL,
    METEORA_DLMM_PROGRAM_ID,
    ORCA_WHIRLPOOL_PROGRAM_ID,
    PUMP_AMM_PROGRAM_ID,
    PUMP_PROGRAM_ID,
    RAYDIUM_AMM_PROGRAM_ID,
    RAYDIUM_CLMM_PROGRAM_ID,
    RAYDIUM_CPMM_PROGRAM_ID,
    WSOL_MINT,
)
from app.detection.amm_parser import decode_amm_pool
from app.detection.meteora_dlmm import (
    decode_meteora_dlmm_pool,
    dlmm_price_token_y_per_token_x,
)
from app.detection.orca_whirlpool import (
    decode_orca_whirlpool_pool,
    whirlpool_price_token_b_per_token_a,
)
from app.detection.raydium_amm import decode_raydium_amm_pool
from app.detection.raydium_clmm import (
    clmm_price_token1_per_token0,
    decode_raydium_clmm_pool,
)
from app.detection.raydium_cpmm import decode_raydium_cpmm_pool
from app.sources.rpc import rpc_pool

LAMPORTS_PER_SOL = Decimal("1000000000")
PUMP_TOKEN_DECIMALS = 6
PUMP_BONDING_CURVE_MIN_SIZE = 49
POOL_LOOKUP_RETRY_SECONDS = 30.0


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
        self._selected_pools: dict[str, str] = {}
        self._mint_metadata: dict[str, dict[str, int]] = {}
        self._pool_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._raydium_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._cpmm_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._clmm_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._meteora_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._orca_lookup_cache: dict[str, tuple[float, str | None]] = {}
        self._pool_discovery: dict[str, str] = {}
        self._pool_protocols: dict[str, str] = {}
        self._dex_pairs_cache: dict[str, tuple[float, list[dict] | None]] = {}
        self._gpa_supported: bool | None = None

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
        data = await rpc_pool.request(
            client, payload, stage="get_account", timeout=10.0
        )
        if data is None:
            return None
        result = data.get("result")
        if not isinstance(result, dict):
            return None
        return result.get("value")

    async def _get_multiple_accounts(
        self,
        addresses: list[str],
        client: httpx.AsyncClient,
        *,
        encoding: str = "jsonParsed",
    ) -> list[dict[str, Any] | None] | None:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getMultipleAccounts",
            "params": [
                addresses,
                {"encoding": encoding, "commitment": "confirmed"},
            ],
        }
        data = await rpc_pool.request(
            client, payload, stage="get_multiple_accounts", timeout=10.0
        )
        if data is None:
            return None
        result = data.get("result") or {}
        if not isinstance(result, dict):
            return None
        values = result.get("value")
        return values if isinstance(values, list) else None

    async def _get_program_accounts(
        self,
        program_id: str,
        filters: list[dict[str, Any]],
        client: httpx.AsyncClient,
    ) -> list[dict[str, Any]] | None:
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getProgramAccounts",
            "params": [
                program_id,
                {
                    "encoding": "base64",
                    "commitment": "confirmed",
                    "dataSlice": {"offset": 0, "length": 0},
                    "filters": filters,
                },
            ],
        }
        data = await rpc_pool.request(
            client, payload, stage="get_program_accounts", timeout=10.0
        )
        if data is None:
            return None
        result = data.get("result")
        return result if isinstance(result, list) else None

    async def _get_dexscreener_pairs(
        self, mint: str, client: httpx.AsyncClient
    ) -> list[dict] | None:
        now = asyncio.get_running_loop().time()
        cached = self._dex_pairs_cache.get(mint)
        if cached is not None and now - cached[0] < POOL_LOOKUP_RETRY_SECONDS:
            return cached[1]
        try:
            response = await client.get(
                DEXSCREENER_TOKEN_URL.format(mint), timeout=10.0
            )
            response.raise_for_status()
            pairs = response.json()
        except (httpx.HTTPError, ValueError):
            pairs = None
        if not isinstance(pairs, list):
            pairs = None
        self._dex_pairs_cache[mint] = (now, pairs)
        return pairs

    async def find_pump_amm_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        """Find the PumpSwap pool for a graduated token.

        Prefer on-chain discovery. Some RPC tiers reject getProgramAccounts,
        so fall back to DexScreener's PumpSwap pair address and verify it by
        decoding the pool on-chain before use.
        """
        now = asyncio.get_running_loop().time()
        cached = self._pool_lookup_cache.get(mint)
        if cached is not None and now - cached[0] < POOL_LOOKUP_RETRY_SECONDS:
            return cached[1]

        pool = None
        if self._gpa_supported is not False:
            accounts = await self._get_program_accounts(
                PUMP_AMM_PROGRAM_ID,
                [
                    {"memcmp": {"offset": 43, "bytes": mint}},
                    {"memcmp": {"offset": 75, "bytes": WSOL_MINT}},
                ],
                client,
            )
            if accounts is None:
                self._gpa_supported = False
            else:
                self._gpa_supported = True
                if accounts:
                    pool = accounts[0].get("pubkey")
                if pool is None:
                    accounts = await self._get_program_accounts(
                        PUMP_AMM_PROGRAM_ID,
                        [{"memcmp": {"offset": 43, "bytes": mint}}],
                        client,
                    )
                    if accounts is None:
                        self._gpa_supported = False
                    elif accounts:
                        pool = accounts[0].get("pubkey")
            if pool is not None:
                self._pool_discovery[mint] = "pump_amm_gpa"

        if pool is None:
            pairs = await self._get_dexscreener_pairs(mint, client)
            candidates = [
                pair
                for pair in pairs or []
                if pair.get("dexId") == "pumpswap"
                and pair.get("pairAddress")
            ]
            if candidates:
                best = max(
                    candidates,
                    key=lambda pair: float(
                        (pair.get("liquidity") or {}).get("usd") or 0
                    ),
                )
                pool = best["pairAddress"]
                self._pool_discovery[mint] = "dexscreener"

        self._pool_lookup_cache[mint] = (now, pool)
        if pool is not None:
            self._pool_protocols[mint] = "pumpswap"
        return pool

    async def find_raydium_amm_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        """Find a Raydium AMM v4 pool via DexScreener, verified on-chain later."""
        now = asyncio.get_running_loop().time()
        cached = self._raydium_lookup_cache.get(mint)
        if cached is not None and now - cached[0] < POOL_LOOKUP_RETRY_SECONDS:
            return cached[1]

        pairs = await self._get_dexscreener_pairs(mint, client)
        candidates = [
            pair
            for pair in pairs or []
            if pair.get("dexId") == "raydium" and pair.get("pairAddress")
        ]
        wsol_quoted = [
            pair
            for pair in candidates
            if (pair.get("quoteToken") or {}).get("address") == WSOL_MINT
        ]
        if wsol_quoted:
            candidates = wsol_quoted

        pool = None
        if candidates:
            ordered = sorted(
                candidates,
                key=lambda pair: float(
                    (pair.get("liquidity") or {}).get("usd") or 0
                ),
                reverse=True,
            )
            for pair in ordered:
                address = pair["pairAddress"]
                try:
                    account = await self._get_account(address, client)
                except (httpx.HTTPError, ValueError):
                    continue
                if not account or account.get("owner") != RAYDIUM_AMM_PROGRAM_ID:
                    continue
                encoded = (account.get("data") or [None])[0]
                if not encoded:
                    continue
                decoded = decode_raydium_amm_pool(base64.b64decode(encoded))
                if decoded is None:
                    continue
                if mint not in (decoded["coin_mint"], decoded["pc_mint"]):
                    continue
                pool = address
                break

        if pool is not None:
            self._pool_discovery[mint] = "dexscreener"
            self._pool_protocols[mint] = "raydium_amm"

        self._raydium_lookup_cache[mint] = (now, pool)
        return pool

    async def find_raydium_cpmm_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        """Find a Raydium CPMM pool via DexScreener, verified on-chain."""
        now = asyncio.get_running_loop().time()
        cached = self._cpmm_lookup_cache.get(mint)
        if cached is not None and now - cached[0] < POOL_LOOKUP_RETRY_SECONDS:
            return cached[1]

        pairs = await self._get_dexscreener_pairs(mint, client)
        candidates = [
            pair
            for pair in pairs or []
            if pair.get("dexId") == "raydium" and pair.get("pairAddress")
        ]
        wsol_quoted = [
            pair
            for pair in candidates
            if (pair.get("quoteToken") or {}).get("address") == WSOL_MINT
        ]
        if wsol_quoted:
            candidates = wsol_quoted

        pool = None
        ordered = sorted(
            candidates,
            key=lambda pair: float(
                (pair.get("liquidity") or {}).get("usd") or 0
            ),
            reverse=True,
        )
        for pair in ordered:
            address = pair["pairAddress"]
            try:
                account = await self._get_account(address, client)
            except (httpx.HTTPError, ValueError):
                continue
            if not account or account.get("owner") != RAYDIUM_CPMM_PROGRAM_ID:
                continue
            encoded = (account.get("data") or [None])[0]
            if not encoded:
                continue
            decoded = decode_raydium_cpmm_pool(base64.b64decode(encoded))
            if decoded is None:
                continue
            if mint not in (
                decoded["token_0_mint"],
                decoded["token_1_mint"],
            ):
                continue
            pool = address
            break

        if pool is not None:
            self._pool_discovery[mint] = "dexscreener"
            self._pool_protocols[mint] = "raydium_cpmm"

        self._cpmm_lookup_cache[mint] = (now, pool)
        return pool

    async def _find_verified_pool(
        self,
        mint: str,
        client: httpx.AsyncClient,
        *,
        dex_id: str,
        label: str | None,
        program_id: str,
        protocol: str,
        decoder: Callable[[bytes], dict[str, Any] | None],
        mint_keys: tuple[str, str],
        cache: dict[str, tuple[float, str | None]],
    ) -> str | None:
        """Find a pool from DexScreener hints, then verify owner and layout."""
        now = asyncio.get_running_loop().time()
        cached = cache.get(mint)
        if cached is not None and now - cached[0] < POOL_LOOKUP_RETRY_SECONDS:
            return cached[1]

        pairs = await self._get_dexscreener_pairs(mint, client)
        candidates = []
        for pair in pairs or []:
            if pair.get("dexId") != dex_id or not pair.get("pairAddress"):
                continue
            labels = pair.get("labels") or []
            if label is not None and labels and label not in labels:
                continue
            candidates.append(pair)
        wsol_quoted = [
            pair
            for pair in candidates
            if (pair.get("quoteToken") or {}).get("address") == WSOL_MINT
        ]
        if wsol_quoted:
            candidates = wsol_quoted
        ordered = sorted(
            candidates,
            key=lambda pair: float(
                (pair.get("liquidity") or {}).get("usd") or 0
            ),
            reverse=True,
        )

        pool = None
        for pair in ordered:
            address = pair["pairAddress"]
            try:
                account = await self._get_account(address, client)
            except (httpx.HTTPError, ValueError):
                continue
            if not account or account.get("owner") != program_id:
                continue
            encoded = (account.get("data") or [None])[0]
            if not encoded:
                continue
            decoded = decoder(base64.b64decode(encoded))
            if decoded is None:
                continue
            if mint not in (decoded[mint_keys[0]], decoded[mint_keys[1]]):
                continue
            pool = address
            break

        if pool is not None:
            self._pool_discovery[mint] = "dexscreener"
            self._pool_protocols[mint] = protocol

        cache[mint] = (now, pool)
        return pool

    async def find_raydium_clmm_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        return await self._find_verified_pool(
            mint,
            client,
            dex_id="raydium",
            label="CLMM",
            program_id=RAYDIUM_CLMM_PROGRAM_ID,
            protocol="raydium_clmm",
            decoder=decode_raydium_clmm_pool,
            mint_keys=("token_mint_0", "token_mint_1"),
            cache=self._clmm_lookup_cache,
        )

    async def find_meteora_dlmm_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        return await self._find_verified_pool(
            mint,
            client,
            dex_id="meteora",
            label="DLMM",
            program_id=METEORA_DLMM_PROGRAM_ID,
            protocol="meteora_dlmm",
            decoder=decode_meteora_dlmm_pool,
            mint_keys=("token_x_mint", "token_y_mint"),
            cache=self._meteora_lookup_cache,
        )

    async def find_orca_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> str | None:
        return await self._find_verified_pool(
            mint,
            client,
            dex_id="orca",
            label="wp",
            program_id=ORCA_WHIRLPOOL_PROGRAM_ID,
            protocol="orca_whirlpool",
            decoder=decode_orca_whirlpool_pool,
            mint_keys=("token_mint_a", "token_mint_b"),
            cache=self._orca_lookup_cache,
        )

    @staticmethod
    def _token_account_amount(
        account: dict[str, Any] | None, mint: str
    ) -> tuple[int, int] | None:
        parsed = (account or {}).get("data", {}).get("parsed") or {}
        info = parsed.get("info") or {}
        if info.get("mint") != mint:
            return None
        token_amount = info.get("tokenAmount") or {}
        try:
            return int(token_amount["amount"]), int(token_amount["decimals"])
        except (KeyError, TypeError, ValueError):
            return None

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
        self._selected_pools.pop(mint, None)
        self._mint_metadata.pop(mint, None)
        self._pool_lookup_cache.pop(mint, None)
        self._raydium_lookup_cache.pop(mint, None)
        self._cpmm_lookup_cache.pop(mint, None)
        self._clmm_lookup_cache.pop(mint, None)
        self._meteora_lookup_cache.pop(mint, None)
        self._orca_lookup_cache.pop(mint, None)
        self._pool_discovery.pop(mint, None)
        self._pool_protocols.pop(mint, None)
        self._dex_pairs_cache.pop(mint, None)

    async def _get_amm_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        try:
            account = await self._get_account(pool_address, client)
        except (httpx.HTTPError, ValueError):
            return None
        if not account or account.get("owner") != PUMP_AMM_PROGRAM_ID:
            return None

        encoded = (account.get("data") or [None])[0]
        if not encoded:
            return None
        pool = decode_amm_pool(base64.b64decode(encoded))
        if pool is None or pool["base_mint"] != mint:
            return None

        vaults = await self._get_multiple_accounts(
            [pool["base_vault"], pool["quote_vault"]], client
        )
        if not vaults or len(vaults) < 2:
            return None
        base = self._token_account_amount(vaults[0], mint)
        quote = self._token_account_amount(vaults[1], pool["quote_mint"])
        if base is None or quote is None:
            return None

        base_raw, base_decimals = base
        quote_raw, quote_decimals = quote
        base_reserves = Decimal(base_raw) / (Decimal(10) ** base_decimals)
        quote_reserves = Decimal(quote_raw) / (Decimal(10) ** quote_decimals)
        if base_reserves <= 0 or quote_reserves <= 0:
            return None

        virtual_quote_reserves = Decimal(
            pool.get("virtual_quote_reserves", 0)
        ) / (Decimal(10) ** quote_decimals)
        effective_quote_reserves = quote_reserves + virtual_quote_reserves
        if effective_quote_reserves <= 0:
            return None

        price_quote = effective_quote_reserves / base_reserves
        state: dict[str, Any] = {
            "token_decimals": base_decimals,
            "price_quote": price_quote,
            "quote_mint": pool["quote_mint"],
            "base_reserves": base_reserves,
            "quote_reserves": quote_reserves,
            "effective_quote_reserves": effective_quote_reserves,
            "virtual_quote_reserves": pool.get("virtual_quote_reserves", 0),
            "virtual_quote_reserves_ui": virtual_quote_reserves,
            "liquidity_quote": effective_quote_reserves * 2,
            "amm_pool": pool_address,
            "source": "solana",
            "raw_reference": {
                "amm_pool": pool_address,
                "base_vault": pool["base_vault"],
                "quote_vault": pool["quote_vault"],
                "mint": mint,
                "pool_discovery": self._pool_discovery.get(mint, "provided"),
            },
        }
        if metadata is not None:
            total_supply_ui = Decimal(metadata["supply"]) / (
                Decimal(10) ** metadata["decimals"]
            )
            state["token_total_supply"] = metadata["supply"]
            state["token_total_supply_ui"] = total_supply_ui
        if pool["quote_mint"] == WSOL_MINT:
            state["price_sol"] = price_quote
            state["liquidity_sol"] = effective_quote_reserves * 2
            if metadata is not None:
                state["market_cap_sol"] = (
                    state["token_total_supply_ui"] * price_quote
                )

        self._selected_pools[mint] = pool_address
        self._pool_protocols[mint] = "pumpswap"
        return state

    async def _get_raydium_amm_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        try:
            account = await self._get_account(pool_address, client)
        except (httpx.HTTPError, ValueError):
            return None
        if not account or account.get("owner") != RAYDIUM_AMM_PROGRAM_ID:
            return None

        encoded = (account.get("data") or [None])[0]
        if not encoded:
            return None
        pool = decode_raydium_amm_pool(base64.b64decode(encoded))
        if pool is None:
            return None

        if pool["coin_mint"] == mint:
            base_vault = pool["coin_vault"]
            quote_vault = pool["pc_vault"]
            quote_mint = pool["pc_mint"]
        elif pool["pc_mint"] == mint:
            base_vault = pool["pc_vault"]
            quote_vault = pool["coin_vault"]
            quote_mint = pool["coin_mint"]
        else:
            return None

        vaults = await self._get_multiple_accounts(
            [base_vault, quote_vault], client
        )
        if not vaults or len(vaults) < 2:
            return None
        base = self._token_account_amount(vaults[0], mint)
        quote = self._token_account_amount(vaults[1], quote_mint)
        if base is None or quote is None:
            return None

        base_raw, base_decimals = base
        quote_raw, quote_decimals = quote
        base_reserves = Decimal(base_raw) / (Decimal(10) ** base_decimals)
        quote_reserves = Decimal(quote_raw) / (Decimal(10) ** quote_decimals)
        if base_reserves <= 0 or quote_reserves <= 0:
            return None

        price_quote = quote_reserves / base_reserves
        state: dict[str, Any] = {
            "token_decimals": base_decimals,
            "price_quote": price_quote,
            "quote_mint": quote_mint,
            "base_reserves": base_reserves,
            "quote_reserves": quote_reserves,
            "liquidity_quote": quote_reserves * 2,
            "amm_pool": pool_address,
            "source": "solana",
            "raw_reference": {
                "amm_pool": pool_address,
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "mint": mint,
                "protocol": "raydium_amm",
                "pool_discovery": self._pool_discovery.get(
                    mint, "dexscreener"
                ),
            },
        }
        if metadata is not None:
            total_supply_ui = Decimal(metadata["supply"]) / (
                Decimal(10) ** metadata["decimals"]
            )
            state["token_total_supply"] = metadata["supply"]
            state["token_total_supply_ui"] = total_supply_ui
        if quote_mint == WSOL_MINT:
            state["price_sol"] = price_quote
            state["liquidity_sol"] = quote_reserves * 2
            if metadata is not None:
                state["market_cap_sol"] = (
                    state["token_total_supply_ui"] * price_quote
                )

        self._selected_pools[mint] = pool_address
        self._pool_protocols[mint] = "raydium_amm"
        return state

    async def _get_raydium_cpmm_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        try:
            account = await self._get_account(pool_address, client)
        except (httpx.HTTPError, ValueError):
            return None
        if not account or account.get("owner") != RAYDIUM_CPMM_PROGRAM_ID:
            return None

        encoded = (account.get("data") or [None])[0]
        if not encoded:
            return None
        pool = decode_raydium_cpmm_pool(base64.b64decode(encoded))
        if pool is None:
            return None

        if pool["token_0_mint"] == mint:
            base_vault = pool["token_0_vault"]
            quote_vault = pool["token_1_vault"]
            quote_mint = pool["token_1_mint"]
        elif pool["token_1_mint"] == mint:
            base_vault = pool["token_1_vault"]
            quote_vault = pool["token_0_vault"]
            quote_mint = pool["token_0_mint"]
        else:
            return None

        vaults = await self._get_multiple_accounts(
            [base_vault, quote_vault], client
        )
        if not vaults or len(vaults) < 2:
            return None
        base = self._token_account_amount(vaults[0], mint)
        quote = self._token_account_amount(vaults[1], quote_mint)
        if base is None or quote is None:
            return None

        base_raw, base_decimals = base
        quote_raw, quote_decimals = quote
        base_reserves = Decimal(base_raw) / (Decimal(10) ** base_decimals)
        quote_reserves = Decimal(quote_raw) / (Decimal(10) ** quote_decimals)
        if base_reserves <= 0 or quote_reserves <= 0:
            return None

        price_quote = quote_reserves / base_reserves
        state: dict[str, Any] = {
            "token_decimals": base_decimals,
            "price_quote": price_quote,
            "quote_mint": quote_mint,
            "base_reserves": base_reserves,
            "quote_reserves": quote_reserves,
            "liquidity_quote": quote_reserves * 2,
            "amm_pool": pool_address,
            "source": "solana",
            "raw_reference": {
                "amm_pool": pool_address,
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "mint": mint,
                "protocol": "raydium_cpmm",
                "pool_discovery": self._pool_discovery.get(
                    mint, "dexscreener"
                ),
            },
        }
        if metadata is not None:
            total_supply_ui = Decimal(metadata["supply"]) / (
                Decimal(10) ** metadata["decimals"]
            )
            state["token_total_supply"] = metadata["supply"]
            state["token_total_supply_ui"] = total_supply_ui
        if quote_mint == WSOL_MINT:
            state["price_sol"] = price_quote
            state["liquidity_sol"] = quote_reserves * 2
            if metadata is not None:
                state["market_cap_sol"] = (
                    state["token_total_supply_ui"] * price_quote
                )

        self._selected_pools[mint] = pool_address
        self._pool_protocols[mint] = "raydium_cpmm"
        return state

    async def _get_owned_account_data(
        self,
        address: str,
        client: httpx.AsyncClient,
        program_id: str,
    ) -> bytes | None:
        try:
            account = await self._get_account(address, client)
        except (httpx.HTTPError, ValueError):
            return None
        if not account or account.get("owner") != program_id:
            return None
        encoded = (account.get("data") or [None])[0]
        if not encoded:
            return None
        return base64.b64decode(encoded)

    async def _get_oriented_pool_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
        *,
        protocol: str,
        pool: dict[str, Any],
        mint_keys: tuple[str, str],
        vault_keys: tuple[str, str],
        price_from_decimals: Callable[[int, int], Decimal | None],
        reference: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        mint0 = pool[mint_keys[0]]
        mint1 = pool[mint_keys[1]]
        if mint == mint0:
            base_is_first = True
            quote_mint = mint1
        elif mint == mint1:
            base_is_first = False
            quote_mint = mint0
        else:
            return None

        vault0 = pool[vault_keys[0]]
        vault1 = pool[vault_keys[1]]
        vaults = await self._get_multiple_accounts([vault0, vault1], client)
        if not vaults or len(vaults) < 2:
            return None
        token0 = self._token_account_amount(vaults[0], mint0)
        token1 = self._token_account_amount(vaults[1], mint1)
        if token0 is None or token1 is None:
            return None

        raw0, decimals0 = token0
        raw1, decimals1 = token1
        reserves0 = Decimal(raw0) / (Decimal(10) ** decimals0)
        reserves1 = Decimal(raw1) / (Decimal(10) ** decimals1)
        if reserves0 <= 0 or reserves1 <= 0:
            return None

        price_token1_per_token0 = price_from_decimals(decimals0, decimals1)
        if price_token1_per_token0 is None or price_token1_per_token0 <= 0:
            return None

        if base_is_first:
            base_decimals = decimals0
            base_reserves = reserves0
            quote_reserves = reserves1
            price_quote = price_token1_per_token0
            base_vault, quote_vault = vault0, vault1
        else:
            base_decimals = decimals1
            base_reserves = reserves1
            quote_reserves = reserves0
            price_quote = Decimal(1) / price_token1_per_token0
            base_vault, quote_vault = vault1, vault0

        state: dict[str, Any] = {
            "token_decimals": base_decimals,
            "price_quote": price_quote,
            "quote_mint": quote_mint,
            "base_reserves": base_reserves,
            "quote_reserves": quote_reserves,
            "liquidity_quote": quote_reserves * 2,
            "amm_pool": pool_address,
            "source": "solana",
            "raw_reference": {
                "amm_pool": pool_address,
                "base_vault": base_vault,
                "quote_vault": quote_vault,
                "mint": mint,
                "protocol": protocol,
                "pool_discovery": self._pool_discovery.get(mint, "provided"),
                **(reference or {}),
            },
        }
        if metadata is not None:
            total_supply_ui = Decimal(metadata["supply"]) / (
                Decimal(10) ** metadata["decimals"]
            )
            state["token_total_supply"] = metadata["supply"]
            state["token_total_supply_ui"] = total_supply_ui
        if quote_mint == WSOL_MINT:
            state["price_sol"] = price_quote
            state["liquidity_sol"] = quote_reserves * 2
            if metadata is not None:
                state["market_cap_sol"] = (
                    state["token_total_supply_ui"] * price_quote
                )

        self._selected_pools[mint] = pool_address
        self._pool_protocols[mint] = protocol
        return state

    async def _get_raydium_clmm_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        data = await self._get_owned_account_data(
            pool_address, client, RAYDIUM_CLMM_PROGRAM_ID
        )
        if data is None:
            return None
        pool = decode_raydium_clmm_pool(data)
        if pool is None:
            return None
        return await self._get_oriented_pool_state(
            mint,
            pool_address,
            client,
            metadata,
            protocol="raydium_clmm",
            pool=pool,
            mint_keys=("token_mint_0", "token_mint_1"),
            vault_keys=("token_vault_0", "token_vault_1"),
            price_from_decimals=(
                lambda decimals_0, decimals_1: clmm_price_token1_per_token0(
                    pool["sqrt_price_x64"], decimals_0, decimals_1
                )
            ),
            reference={
                "sqrt_price_x64": pool["sqrt_price_x64"],
                "tick_current": pool["tick_current"],
            },
        )

    async def _get_meteora_dlmm_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        data = await self._get_owned_account_data(
            pool_address, client, METEORA_DLMM_PROGRAM_ID
        )
        if data is None:
            return None
        pool = decode_meteora_dlmm_pool(data)
        if pool is None:
            return None
        return await self._get_oriented_pool_state(
            mint,
            pool_address,
            client,
            metadata,
            protocol="meteora_dlmm",
            pool=pool,
            mint_keys=("token_x_mint", "token_y_mint"),
            vault_keys=("reserve_x", "reserve_y"),
            price_from_decimals=(
                lambda decimals_x, decimals_y: dlmm_price_token_y_per_token_x(
                    pool["active_id"],
                    pool["bin_step"],
                    decimals_x,
                    decimals_y,
                )
            ),
            reference={
                "active_id": pool["active_id"],
                "bin_step": pool["bin_step"],
            },
        )

    async def _get_orca_whirlpool_state(
        self,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        data = await self._get_owned_account_data(
            pool_address, client, ORCA_WHIRLPOOL_PROGRAM_ID
        )
        if data is None:
            return None
        pool = decode_orca_whirlpool_pool(data)
        if pool is None:
            return None
        return await self._get_oriented_pool_state(
            mint,
            pool_address,
            client,
            metadata,
            protocol="orca_whirlpool",
            pool=pool,
            mint_keys=("token_mint_a", "token_mint_b"),
            vault_keys=("token_vault_a", "token_vault_b"),
            price_from_decimals=(
                lambda decimals_a, decimals_b: (
                    whirlpool_price_token_b_per_token_a(
                        pool["sqrt_price"], decimals_a, decimals_b
                    )
                )
            ),
            reference={"sqrt_price": pool["sqrt_price"]},
        )

    async def _get_pool_state_by_protocol(
        self,
        protocol: str,
        mint: str,
        pool_address: str,
        client: httpx.AsyncClient,
        metadata: dict[str, int] | None,
    ) -> dict[str, Any] | None:
        if protocol == "raydium_amm":
            return await self._get_raydium_amm_state(
                mint, pool_address, client, metadata
            )
        if protocol == "raydium_cpmm":
            return await self._get_raydium_cpmm_state(
                mint, pool_address, client, metadata
            )
        if protocol == "raydium_clmm":
            return await self._get_raydium_clmm_state(
                mint, pool_address, client, metadata
            )
        if protocol == "meteora_dlmm":
            return await self._get_meteora_dlmm_state(
                mint, pool_address, client, metadata
            )
        if protocol == "orca_whirlpool":
            return await self._get_orca_whirlpool_state(
                mint, pool_address, client, metadata
            )
        return await self._get_amm_state(
            mint, pool_address, client, metadata
        )

    async def _find_supported_pool(
        self, mint: str, client: httpx.AsyncClient
    ) -> tuple[str | None, str | None]:
        finders = (
            (self.find_pump_amm_pool, "pumpswap"),
            (self.find_raydium_amm_pool, "raydium_amm"),
            (self.find_raydium_cpmm_pool, "raydium_cpmm"),
            (self.find_raydium_clmm_pool, "raydium_clmm"),
            (self.find_meteora_dlmm_pool, "meteora_dlmm"),
            (self.find_orca_pool, "orca_whirlpool"),
        )
        for finder, default_protocol in finders:
            pool = await finder(mint, client)
            if pool:
                return pool, self._pool_protocols.get(mint, default_protocol)
        return None, None

    async def get_state(
        self,
        mint: str,
        client: httpx.AsyncClient,
        account_candidates: list[str] | None = None,
        *,
        pool_address: str | None = None,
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

        pool = pool_address or self._selected_pools.get(mint)
        if pool:
            protocol = (
                "pumpswap"
                if pool_address
                else self._pool_protocols.get(mint, "pumpswap")
            )
            amm_state = await self._get_pool_state_by_protocol(
                protocol, mint, pool, client, metadata
            )
            if amm_state is not None:
                return amm_state
            if self._selected_pools.get(mint) == pool:
                self._selected_pools.pop(mint, None)
                self._pool_protocols.pop(mint, None)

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

            if state["bonding_curve_complete"]:
                pool_address, protocol = await self._find_supported_pool(
                    mint, client
                )
                if pool_address is not None and protocol is not None:
                    self._selected_pools[mint] = pool_address
                    self._pool_protocols[mint] = protocol
                    amm_state = await self._get_pool_state_by_protocol(
                        protocol, mint, pool_address, client, metadata
                    )
                    if amm_state is not None:
                        amm_state["bonding_curve_complete"] = True
                        return amm_state
                    self._selected_pools.pop(mint, None)
                    self._pool_protocols.pop(mint, None)

                # Never keep returning a frozen curve price after graduation.
                # External enrichment may still fill USD price/market cap.
                graduated: dict[str, Any] = {
                    "bonding_curve_complete": True,
                    "token_decimals": token_decimals,
                    "source": "solana_graduated",
                    "raw_reference": {
                        "bonding_curve_account": address,
                        "mint": mint,
                        "graduated": True,
                    },
                }
                if metadata is not None:
                    graduated["token_total_supply"] = metadata["supply"]
                    graduated["token_total_supply_ui"] = (
                        Decimal(metadata["supply"])
                        / (Decimal(10) ** token_decimals)
                    )
                self._selected_accounts[mint] = address
                return graduated

            if state["liquidity_sol"] <= Decimal("1000000"):
                state["source"] = "solana"
                state["raw_reference"] = {
                    "bonding_curve_account": address,
                    "mint": mint,
                }
                self._selected_accounts[mint] = address
                return state

        # No Pump.fun curve account was present in the transaction candidates,
        # which is normal for a direct DEX swap after graduation. Try verified
        # pool discovery so checkpoints still receive on-chain SOL state.
        pool_address, protocol = await self._find_supported_pool(mint, client)
        if pool_address is not None and protocol is not None:
            self._selected_pools[mint] = pool_address
            self._pool_protocols[mint] = protocol
            amm_state = await self._get_pool_state_by_protocol(
                protocol, mint, pool_address, client, metadata
            )
            if amm_state is not None:
                return amm_state
            self._selected_pools.pop(mint, None)
            self._pool_protocols.pop(mint, None)
        return None
