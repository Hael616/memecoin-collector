from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import httpx

from app.config import (
    BITQUERY_API_KEY,
    BITQUERY_GRAPHQL_URL,
    DEXSCREENER_TOKEN_URL,
    ONCHAIN_STATE_REFRESH_SECONDS,
    SUPPLEMENTARY_MISSING_RETRY_SECONDS,
    SUPPLEMENTARY_STATE_REFRESH_SECONDS,
    WSOL_MINT,
)
from app.detection.amm_parser import apply_quote_price_sol
from app.sources.onchain import OnChainTokenStateSource

USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"


def _decimal(value: Any) -> Decimal | None:
    try:
        if value is None:
            return None
        parsed = Decimal(str(value))
        return parsed if parsed.is_finite() else None
    except (TypeError, ValueError):
        return None


def _positive_decimal(value: Any) -> Decimal | None:
    parsed = _decimal(value)
    return parsed if parsed is not None and parsed > 0 else None


class DexScreenerSource:
    async def get_state(
        self, mint: str, client: httpx.AsyncClient
    ) -> dict[str, Any] | None:
        response = await client.get(DEXSCREENER_TOKEN_URL.format(mint), timeout=10.0)
        response.raise_for_status()
        pairs = response.json()
        if not isinstance(pairs, list) or not pairs:
            return None
        pair = max(
            pairs,
            key=lambda item: float(
                _positive_decimal(item.get("liquidity", {}).get("usd")) or 0
            ),
        )
        liquidity = pair.get("liquidity", {})
        volume = pair.get("volume", {})
        price_usd = _positive_decimal(pair.get("priceUsd"))
        price_native = _positive_decimal(pair.get("priceNative"))
        quote_address = (pair.get("quoteToken") or {}).get("address")
        quote_price_usd = (
            price_usd / price_native
            if price_usd is not None and price_native is not None
            else None
        )
        return {
            "price": price_usd,
            "quote_price_usd": quote_price_usd,
            # Only meaningful when the pair is actually quoted in SOL.
            "sol_price_usd": (
                quote_price_usd if quote_address == WSOL_MINT else None
            ),
            "market_cap": _positive_decimal(pair.get("marketCap") or pair.get("fdv")),
            "liquidity": _positive_decimal(liquidity.get("usd")),
            "liquidity_unit": "USD",
            "volume": _positive_decimal(volume.get("m5") or volume.get("h1")),
            "source": "dexscreener",
            "raw_reference": {
                "pair_address": pair.get("pairAddress"),
                "url": pair.get("url"),
            },
        }


class QuotePriceSource:
    """Resolve an arbitrary pool quote asset into SOL.

    PumpSwap pools can be quoted in WBTC or another token. The pool's own
    reserves give a quote-denominated price; this source converts that quote
    asset to SOL using its deepest WSOL pair, with a USD fallback.
    """

    def __init__(self, ttl_seconds: float = 60.0):
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[float, Decimal | None]] = {}
        self._sol_usd: tuple[float, Decimal | None] | None = None

    async def _pairs(
        self, mint: str, client: httpx.AsyncClient
    ) -> list[dict[str, Any]]:
        response = await client.get(
            DEXSCREENER_TOKEN_URL.format(mint), timeout=10.0
        )
        response.raise_for_status()
        pairs = response.json()
        return pairs if isinstance(pairs, list) else []

    async def get_sol_usd(self, client: httpx.AsyncClient) -> Decimal | None:
        now = asyncio.get_running_loop().time()
        if self._sol_usd is not None and now - self._sol_usd[0] < self._ttl:
            return self._sol_usd[1]

        try:
            pairs = await self._pairs(WSOL_MINT, client)
        except (httpx.HTTPError, ValueError, json.JSONDecodeError):
            return self._sol_usd[1] if self._sol_usd is not None else None

        best: tuple[float, Decimal] | None = None
        for pair in pairs:
            quote = (pair.get("quoteToken") or {}).get("address")
            if quote not in (USDC_MINT, USDT_MINT):
                continue
            price = _positive_decimal(pair.get("priceUsd"))
            if price is None:
                continue
            liquidity = float(
                (pair.get("liquidity") or {}).get("usd") or 0
            )
            if best is None or liquidity > best[0]:
                best = (liquidity, price)

        value = best[1] if best is not None else None
        self._sol_usd = (now, value)
        return value

    async def get_price_sol(
        self, quote_mint: str, client: httpx.AsyncClient
    ) -> Decimal | None:
        """SOL per one UI unit of `quote_mint`."""
        if quote_mint == WSOL_MINT:
            return Decimal(1)

        now = asyncio.get_running_loop().time()
        cached = self._cache.get(quote_mint)
        if cached is not None and now - cached[0] < self._ttl:
            return cached[1]

        try:
            pairs = await self._pairs(quote_mint, client)
        except (httpx.HTTPError, ValueError, json.JSONDecodeError):
            return cached[1] if cached is not None else None

        direct: list[tuple[float, Decimal]] = []
        for pair in pairs:
            quote = (pair.get("quoteToken") or {}).get("address")
            if quote != WSOL_MINT:
                continue
            price = _positive_decimal(pair.get("priceNative"))
            if price is None:
                continue
            liquidity = float(
                (pair.get("liquidity") or {}).get("usd") or 0
            )
            direct.append((liquidity, price))

        if direct:
            value = max(direct, key=lambda item: item[0])[1]
        else:
            usd: Decimal | None = None
            best_liquidity = -1.0
            for pair in pairs:
                price = _positive_decimal(pair.get("priceUsd"))
                if price is None:
                    continue
                liquidity = float(
                    (pair.get("liquidity") or {}).get("usd") or 0
                )
                if liquidity > best_liquidity:
                    best_liquidity = liquidity
                    usd = price
            sol_usd = await self.get_sol_usd(client)
            value = usd / sol_usd if usd is not None and sol_usd else None

        self._cache[quote_mint] = (now, value)
        return value


class BitquerySource:
    trade_query = """
    query ($token: String!) {
      Solana {
        DEXTrades(
          where: {Trade: {Buy: {Currency: {MintAddress: {is: $token}}}}}
          limit: {count: 1}
          orderBy: {descending: Block_Time}
        ) {
          Block { Time }
          Trade { Buy { PriceInUSD } }
        }
      }
    }
    """

    pool_query = """
        query ($token: String!, $pair: String!) {
            Solana {
                DEXTrades(
                    where: {Trade: {Buy: {Currency: {MintAddress: {is: $token}}}}}
                    limit: {count: 1}
                    orderBy: {descending: Block_Time}
                ) {
                    Block { Time }
                    Trade { Buy { PriceInUSD } }
                }
                DEXPools(
                    where: {Pool: {Market: {MarketAddress: {is: $pair}}}}
                    limit: {count: 1}
                    orderBy: {descending: Block_Time}
                ) {
                    Block { Time }
                    Pool {
                        Base { PostAmountInUSD }
                        Quote { PostAmountInUSD }
                        Market { MarketAddress }
                    }
                }
            }
        }
        """

    async def get_state(
        self,
        mint: str,
        client: httpx.AsyncClient,
        pair_address: str | None = None,
    ) -> dict[str, Any] | None:
        if not BITQUERY_API_KEY:
            return None
        query = self.pool_query if pair_address else self.trade_query
        variables = {"token": mint}
        if pair_address:
            variables["pair"] = pair_address
        response = await client.post(
            BITQUERY_GRAPHQL_URL,
            headers={"X-API-KEY": BITQUERY_API_KEY},
            json={"query": query, "variables": variables},
            timeout=10.0,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("errors"):
            raise ValueError(f"Bitquery GraphQL error: {payload['errors']}")
        solana = payload.get("data", {}).get("Solana", {})
        trades = solana.get("DEXTrades", [])
        if not trades:
            return None
        trade = trades[0]
        result = {
            "price": _positive_decimal(
                trade.get("Trade", {}).get("Buy", {}).get("PriceInUSD")
            ),
            "source": "bitquery",
            "raw_reference": {"block_time": trade.get("Block", {}).get("Time")},
        }
        pools = solana.get("DEXPools", [])
        if pools:
            pool = pools[0].get("Pool", {})
            base_usd = _positive_decimal(pool.get("Base", {}).get("PostAmountInUSD"))
            quote_usd = _positive_decimal(pool.get("Quote", {}).get("PostAmountInUSD"))
            if base_usd is not None and quote_usd is not None:
                result["liquidity"] = base_usd + quote_usd
            result["pool_liquidity"] = {
                "base_usd": base_usd,
                "quote_usd": quote_usd,
            }
            result["raw_reference"]["pool"] = {
                "block_time": pools[0].get("Block", {}).get("Time"),
                "pair_address": pool.get("Market", {}).get("MarketAddress"),
            }
        return result


class MarketDataLayer:
    def __init__(
        self,
        *,
        bitquery: BitquerySource | None = None,
        dexscreener: DexScreenerSource | None = None,
        onchain: OnChainTokenStateSource | None = None,
        quote_prices: QuotePriceSource | None = None,
    ):
        self.bitquery = bitquery or BitquerySource()
        self.dexscreener = dexscreener or DexScreenerSource()
        self.onchain = onchain or OnChainTokenStateSource()
        self.quote_prices = quote_prices or QuotePriceSource()
        self._current: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._last_supplementary: dict[str, float] = {}
        self._pool_addresses: dict[str, str] = {}

    async def _get_supplementary_state(
        self, mint: str, client: httpx.AsyncClient
    ) -> dict[str, Any]:
        """Fetch secondary providers; on-chain state remains authoritative."""
        dex_task = asyncio.create_task(self.dexscreener.get_state(mint, client))
        dex_state = None
        try:
            dex_state = await dex_task
        except (httpx.HTTPError, ValueError, json.JSONDecodeError):
            pass
        state: dict[str, Any] = {}
        providers: list[str] = []
        references: dict[str, Any] = {}
        field_sources: dict[str, str] = {}
        pair_address: str | None = None
        if dex_state:
            state.update(dex_state)
            providers.append("dexscreener")
            for field in ("price", "market_cap", "liquidity", "volume"):
                if dex_state.get(field) is not None:
                    field_sources[field] = "dexscreener"
            pair_address = dex_state.get("raw_reference", {}).get("pair_address")
            if dex_state.get("raw_reference") is not None:
                references["dexscreener"] = dex_state["raw_reference"]
        try:
            bitquery_state = await self.bitquery.get_state(
                mint, client, pair_address=pair_address
            )
            if bitquery_state:
                providers.append("bitquery")
                for field in ("price", "market_cap", "liquidity", "volume"):
                    if bitquery_state.get(field) is not None:
                        state[field] = bitquery_state[field]
                        field_sources[field] = "bitquery"
                if bitquery_state.get("raw_reference") is not None:
                    references["bitquery"] = bitquery_state["raw_reference"]
        except (httpx.HTTPError, ValueError, json.JSONDecodeError):
            pass
        if references:
            state["raw_reference"] = references
        if providers:
            state["source"] = "+".join(providers)
        state["sources"] = field_sources
        return state

    async def _refresh(
        self,
        mint: str,
        client: httpx.AsyncClient,
        account_candidates: list[str],
    ) -> None:
        onchain_state = await self.onchain.get_state(
            mint,
            client,
            account_candidates,
            pool_address=self._pool_addresses.get(mint),
        )
        current = self._current.setdefault(mint, {})
        if onchain_state:
            current.update(onchain_state)
            current["source"] = "solana"
            current["raw_reference"] = {
                "onchain": onchain_state.get("raw_reference")
            }
            current["sources"] = {
                field: "solana"
                for field in (
                    "liquidity_sol",
                    "price_sol",
                    "market_cap_sol",
                    "bonding_curve_complete",
                    "virtual_sol_reserves",
                    "virtual_token_reserves",
                )
                if onchain_state.get(field) is not None
            }

        now = asyncio.get_running_loop().time()
        missing_supplementary = any(
            current.get(field) is None for field in ("market_cap", "volume")
        )
        refresh_after = (
            SUPPLEMENTARY_MISSING_RETRY_SECONDS
            if missing_supplementary
            else SUPPLEMENTARY_STATE_REFRESH_SECONDS
        )
        if now - self._last_supplementary.get(mint, 0) >= refresh_after:
            supplementary = await self._get_supplementary_state(mint, client)
            if supplementary:
                for field in (
                    "price",
                    "market_cap",
                    "volume",
                    "sol_price_usd",
                    "liquidity",
                    "liquidity_unit",
                ):
                    if current.get(field) is None and supplementary.get(field) is not None:
                        current[field] = supplementary[field]
                current["supplementary"] = supplementary.get("raw_reference")
                current["raw_reference"] = {
                    "onchain": current.get("raw_reference", {}).get("onchain"),
                    "supplementary": supplementary.get("raw_reference"),
                }
                current["sources"] = {
                    **supplementary.get("sources", {}),
                    **{
                        field: "solana"
                        for field in (
                            "liquidity_sol",
                            "price_sol",
                            "market_cap_sol",
                            "bonding_curve_complete",
                            "virtual_sol_reserves",
                            "virtual_token_reserves",
                        )
                        if current.get(field) is not None
                    },
                }
                if current.get("source") == "solana":
                    current["source"] = "+".join(
                        dict.fromkeys(
                            part
                            for part in [
                                "solana",
                                *supplementary.get("source", "").split("+"),
                            ]
                            if part
                        )
                    )
                elif not current.get("source"):
                    current["source"] = supplementary.get("source", "unknown")
            self._last_supplementary[mint] = now

        if (
            current.get("price_sol") is None
            and current.get("price_quote") is not None
            and current.get("quote_mint")
        ):
            quote_price_sol = await self.quote_prices.get_price_sol(
                current["quote_mint"], client
            )
            if quote_price_sol is not None:
                current.update(
                    apply_quote_price_sol(current, quote_price_sol)
                )
                sources = current.setdefault("sources", {})
                sources["price_sol"] = "solana_pool+quote_sol"
                if current.get("liquidity_sol") is not None:
                    sources["liquidity_sol"] = "solana_pool+quote_sol"
                if current.get("market_cap_sol") is not None:
                    sources["market_cap_sol"] = "solana_pool+quote_sol"

        if current.get("sol_price_usd") is not None:
            if current.get("price_sol") is not None:
                current["price"] = current["price_sol"] * current["sol_price_usd"]
                current.setdefault("sources", {})["price"] = "solana_derived"
            if current.get("market_cap_sol") is not None:
                current["market_cap"] = (
                    current["market_cap_sol"] * current["sol_price_usd"]
                )
                current.setdefault("sources", {})["market_cap"] = "solana_derived"

        if current.get("liquidity_sol") is not None:
            if current.get("sol_price_usd") is not None:
                current["liquidity"] = (
                    current["liquidity_sol"] * current["sol_price_usd"]
                )
                current["liquidity_unit"] = "USD"
            else:
                current["liquidity"] = current["liquidity_sol"]
                current["liquidity_unit"] = "SOL"

        # External fallback: when no on-chain SOL value exists (for example a
        # DEX pool layout we do not decode yet), convert a labeled USD value
        # back to SOL using the SOL/USD price. This never overwrites an
        # on-chain SOL value; it only fills a missing one.
        sol_price_usd = current.get("sol_price_usd")
        if sol_price_usd is not None and sol_price_usd > 0:
            sources = current.setdefault("sources", {})
            if (
                current.get("price_sol") is None
                and current.get("price") is not None
            ):
                current["price_sol"] = current["price"] / sol_price_usd
                sources["price_sol"] = "external_usd/sol"
            if (
                current.get("market_cap_sol") is None
                and current.get("market_cap") is not None
            ):
                current["market_cap_sol"] = (
                    current["market_cap"] / sol_price_usd
                )
                sources["market_cap_sol"] = "external_usd/sol"
            if (
                current.get("liquidity_sol") is None
                and current.get("liquidity") is not None
                and current.get("liquidity_unit") == "USD"
            ):
                current["liquidity_sol"] = (
                    current["liquidity"] / sol_price_usd
                )
                sources["liquidity_sol"] = "external_usd/sol"

        current["market_data_time"] = datetime.now(timezone.utc)

    async def _run(
        self,
        mint: str,
        client: httpx.AsyncClient,
        account_candidates: list[str],
    ) -> None:
        try:
            while True:
                try:
                    await self._refresh(mint, client, account_candidates)
                except Exception as error:
                    self._current.setdefault(mint, {}).update(
                        {"source": "solana_error", "error": str(error)[:500]}
                    )
                await asyncio.sleep(ONCHAIN_STATE_REFRESH_SECONDS)
        except asyncio.CancelledError:
            raise

    async def start_tracking(
        self,
        mint: str,
        client: httpx.AsyncClient,
        account_candidates: list[str],
        *,
        pool_address: str | None = None,
    ) -> None:
        if pool_address:
            self._pool_addresses[mint] = pool_address
        await self._refresh(mint, client, account_candidates)
        existing = self._tasks.get(mint)
        if existing is not None and not existing.done():
            return
        task = asyncio.create_task(self._run(mint, client, account_candidates))
        self._tasks[mint] = task

    def get_current_state(self, mint: str) -> dict[str, Any]:
        return dict(self._current.get(mint, {}))

    async def get_quote_price_sol(
        self, quote_mint: str, client: httpx.AsyncClient
    ) -> Decimal | None:
        return await self.quote_prices.get_price_sol(quote_mint, client)

    async def stop_tracking(self, mint: str) -> None:
        task = self._tasks.pop(mint, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self._current.pop(mint, None)
        self._last_supplementary.pop(mint, None)
        self._pool_addresses.pop(mint, None)
        self.onchain.forget(mint)

    async def get_state(self, mint: str, client: httpx.AsyncClient) -> dict[str, Any]:
        """Return current cached state; snapshots do not poll providers."""
        return self.get_current_state(mint)
