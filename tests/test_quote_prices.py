import asyncio
from decimal import Decimal

from app.config import WSOL_MINT
from app.sources.market_data import (
    USDC_MINT,
    QuotePriceSource,
)

WBTC = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class FakeClient:
    def __init__(self, pairs_by_mint):
        self.pairs_by_mint = pairs_by_mint
        self.calls: list[str] = []

    async def get(self, url, timeout):
        mint = url.rsplit("/", 1)[-1]
        self.calls.append(mint)
        return FakeResponse(self.pairs_by_mint.get(mint, []))


def test_wsol_quote_needs_no_lookup():
    source = QuotePriceSource()
    client = FakeClient({})

    price = asyncio.run(source.get_price_sol(WSOL_MINT, client))

    assert price == Decimal(1)
    assert client.calls == []


def test_direct_wsol_pair_is_used_for_quote_asset():
    source = QuotePriceSource()
    client = FakeClient(
        {
            WBTC: [
                {
                    "quoteToken": {"address": WSOL_MINT},
                    "priceNative": "800.5",
                    "liquidity": {"usd": 1_000_000},
                }
            ]
        }
    )

    price = asyncio.run(source.get_price_sol(WBTC, client))

    assert price == Decimal("800.5")


def test_deepest_direct_pair_wins():
    source = QuotePriceSource()
    client = FakeClient(
        {
            WBTC: [
                {
                    "quoteToken": {"address": WSOL_MINT},
                    "priceNative": "790",
                    "liquidity": {"usd": 100},
                },
                {
                    "quoteToken": {"address": WSOL_MINT},
                    "priceNative": "801",
                    "liquidity": {"usd": 10_000},
                },
            ]
        }
    )

    price = asyncio.run(source.get_price_sol(WBTC, client))

    assert price == Decimal("801")


def test_quote_price_is_cached():
    source = QuotePriceSource(ttl_seconds=60)
    client = FakeClient(
        {
            WBTC: [
                {
                    "quoteToken": {"address": WSOL_MINT},
                    "priceNative": "800",
                    "liquidity": {"usd": 1_000},
                }
            ]
        }
    )

    asyncio.run(source.get_price_sol(WBTC, client))
    asyncio.run(source.get_price_sol(WBTC, client))

    assert client.calls == [WBTC]


def test_usd_fallback_uses_sol_usd():
    quote = "quote-token"
    source = QuotePriceSource()
    client = FakeClient(
        {
            quote: [
                {
                    "quoteToken": {"address": USDC_MINT},
                    "priceUsd": "2",
                    "liquidity": {"usd": 500},
                }
            ],
            WSOL_MINT: [
                {
                    "quoteToken": {"address": USDC_MINT},
                    "priceUsd": "100",
                    "liquidity": {"usd": 1_000_000},
                }
            ],
        }
    )

    price = asyncio.run(source.get_price_sol(quote, client))

    assert price == Decimal("0.02")
