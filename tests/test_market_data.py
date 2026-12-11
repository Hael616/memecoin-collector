import asyncio
from decimal import Decimal

import httpx

from app.sources.market_data import MarketDataLayer
from app.sources.pumpfun import release_observation


class FakeOnChain:
    def __init__(self, state: dict | None = None):
        self.state = state
        self.forgotten: list[str] = []
        self.pool_addresses: list[str | None] = []

    async def get_state(
        self, mint, client, account_candidates, *, pool_address=None
    ):
        self.pool_addresses.append(pool_address)
        return self.state

    def forget(self, mint: str) -> None:
        self.forgotten.append(mint)


class FakeDexScreener:
    def __init__(self, state: dict | None = None):
        self.state = state

    async def get_state(self, mint, client):
        return self.state


class FakeBitquery:
    async def get_state(self, mint, client, pair_address=None):
        return None


class FakeQuotePrices:
    def __init__(self, price=Decimal("800")):
        self.price = price
        self.calls: list[str] = []

    async def get_price_sol(self, quote_mint, client):
        self.calls.append(quote_mint)
        return self.price


def make_layer(
    state: dict | None = None,
    *,
    quote_prices: FakeQuotePrices | None = None,
    dexscreener_state: dict | None = None,
) -> MarketDataLayer:
    return MarketDataLayer(
        onchain=FakeOnChain(state),
        dexscreener=FakeDexScreener(dexscreener_state),
        bitquery=FakeBitquery(),
        quote_prices=quote_prices or FakeQuotePrices(),
    )


def test_start_tracking_is_idempotent_for_repeated_buys():
    async def scenario():
        layer = make_layer()
        async with httpx.AsyncClient() as client:
            await layer.start_tracking("mint", client, [])
            first_task = layer._tasks["mint"]

            await layer.start_tracking("mint", client, [])
            second_task = layer._tasks["mint"]

            assert first_task is second_task
            assert len(layer._tasks) == 1

            await layer.stop_tracking("mint")

        assert layer._tasks == {}
        assert layer.onchain.forgotten == ["mint"]

    asyncio.run(scenario())


def test_refresh_keeps_onchain_values_and_stop_clears_state():
    async def scenario():
        layer = make_layer(
            {
                "price_sol": Decimal("0.5"),
                "liquidity_sol": Decimal("10"),
                "source": "solana",
            }
        )
        async with httpx.AsyncClient() as client:
            await layer.start_tracking("mint", client, [])
            current = layer.get_current_state("mint")
            assert current["price_sol"] == Decimal("0.5")
            assert current["liquidity_sol"] == Decimal("10")

            await layer.stop_tracking("mint")

        assert layer.get_current_state("mint") == {}

    asyncio.run(scenario())


def test_shared_mint_tracking_survives_until_last_observation_finishes():
    async def scenario():
        layer = make_layer()
        first = asyncio.create_task(asyncio.sleep(3600))
        second = asyncio.create_task(asyncio.sleep(3600))
        active = {"mint": {first, second}}

        release_observation(first, "mint", layer, active)
        await asyncio.sleep(0)

        # The second observation still needs the shared refresh poller.
        assert active["mint"] == {second}
        assert layer.onchain.forgotten == []

        release_observation(second, "mint", layer, active)
        await asyncio.sleep(0)

        assert "mint" not in active
        assert layer.onchain.forgotten == ["mint"]

        second.cancel()
        await asyncio.gather(second, return_exceptions=True)

    asyncio.run(scenario())


def test_amm_pool_address_is_passed_to_onchain_reads_and_cleared():
    async def scenario():
        layer = make_layer({"price_sol": Decimal("0.25")})
        async with httpx.AsyncClient() as client:
            await layer.start_tracking(
                "mint", client, [], pool_address="pool-address"
            )
            assert set(layer.onchain.pool_addresses) == {"pool-address"}
            assert layer._pool_addresses["mint"] == "pool-address"

            await layer.stop_tracking("mint")

        assert layer._pool_addresses == {}
        assert layer.get_current_state("mint") == {}

    asyncio.run(scenario())


def test_non_wsol_pool_state_is_converted_to_sol():
    async def scenario():
        quote_prices = FakeQuotePrices(Decimal("800"))
        layer = make_layer(
            {
                "price_quote": Decimal("0.000002"),
                "quote_mint": "quote-token",
                "quote_reserves": Decimal("2"),
                "token_total_supply_ui": Decimal("1000000000"),
                "source": "solana",
            },
            quote_prices=quote_prices,
        )
        async with httpx.AsyncClient() as client:
            await layer.start_tracking(
                "mint", client, [], pool_address="pool-address"
            )
            state = layer.get_current_state("mint")

            assert state["price_sol"] == Decimal("0.0016")
            assert state["liquidity_sol"] == Decimal("3200")
            assert state["market_cap_sol"] == Decimal("1600000")
            assert state["sources"]["price_sol"] == "solana_pool+quote_sol"
            assert quote_prices.calls[0] == "quote-token"

            await layer.stop_tracking("mint")

    asyncio.run(scenario())


def test_external_usd_values_fill_missing_sol_values_with_provenance():
    async def scenario():
        layer = make_layer(
            None,
            dexscreener_state={
                "price": Decimal("0.00002"),
                "market_cap": Decimal("20000"),
                "liquidity": Decimal("4000"),
                "liquidity_unit": "USD",
                "sol_price_usd": Decimal("200"),
                "source": "dexscreener",
                "raw_reference": {"pair_address": "pair"},
            },
        )
        async with httpx.AsyncClient() as client:
            await layer.start_tracking("mint", client, [])
            state = layer.get_current_state("mint")

            assert state["price_sol"] == Decimal("0.0000001")
            assert state["market_cap_sol"] == Decimal("100")
            assert state["liquidity_sol"] == Decimal("20")
            assert state["sources"]["price_sol"] == "external_usd/sol"
            assert state["sources"]["market_cap_sol"] == "external_usd/sol"
            assert state["sources"]["liquidity_sol"] == "external_usd/sol"
            assert state["sources"]["price"] == "dexscreener"

            await layer.stop_tracking("mint")

    asyncio.run(scenario())


def test_external_usd_does_not_overwrite_onchain_sol_values():
    async def scenario():
        layer = make_layer(
            {
                "price_sol": Decimal("0.5"),
                "market_cap_sol": Decimal("1000"),
                "liquidity_sol": Decimal("10"),
                "source": "solana",
            },
            dexscreener_state={
                "price": Decimal("999"),
                "market_cap": Decimal("999999"),
                "liquidity": Decimal("999"),
                "liquidity_unit": "USD",
                "sol_price_usd": Decimal("200"),
                "source": "dexscreener",
            },
        )
        async with httpx.AsyncClient() as client:
            await layer.start_tracking("mint", client, [])
            state = layer.get_current_state("mint")

            # On-chain SOL values stay authoritative.
            assert state["price_sol"] == Decimal("0.5")
            assert state["market_cap_sol"] == Decimal("1000")
            assert state["liquidity_sol"] == Decimal("10")
            assert state["sources"]["price_sol"] == "solana"
            assert state["sources"]["market_cap_sol"] == "solana"
            assert state["sources"]["liquidity_sol"] == "solana"
            # USD values are derived from the on-chain SOL values instead of
            # trusting the external USD numbers.
            assert state["price"] == Decimal("100")
            assert state["market_cap"] == Decimal("200000")
            assert state["liquidity"] == Decimal("2000")

            await layer.stop_tracking("mint")

    asyncio.run(scenario())
