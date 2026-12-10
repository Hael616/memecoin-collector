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
    async def get_state(self, mint, client):
        return None


class FakeBitquery:
    async def get_state(self, mint, client, pair_address=None):
        return None


def make_layer(state: dict | None = None) -> MarketDataLayer:
    return MarketDataLayer(
        onchain=FakeOnChain(state),
        dexscreener=FakeDexScreener(),
        bitquery=FakeBitquery(),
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
