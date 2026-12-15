import asyncio
import base64
import json
import struct
from decimal import Decimal
from pathlib import Path

from app.config import (
    PUMP_PROGRAM_ID,
    RAYDIUM_CLMM_PROGRAM_ID,
)
from app.sources.onchain import OnChainTokenStateSource

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}_pool.json").read_text())


def build_completed_curve() -> bytes:
    return b"\x00" * 8 + struct.pack(
        "<QQQQQ?",
        1_073_000_000 * 10**6,
        30_000_000_000,
        0,
        0,
        1_000_000_000 * 10**6,
        True,
    )


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class ConcentratedClient:
    def __init__(
        self,
        fixture: dict,
        *,
        dex_id: str,
        labels: list[str],
        pool_owner: str | None = None,
    ):
        self.fixture = fixture
        self.pool_owner = pool_owner or fixture["owner"]
        self.mint_supply = 1_000_000_000 * 10**6
        self.gpa_calls = 0
        self.dex_pairs = [
            {
                "dexId": dex_id,
                "pairAddress": fixture["address"],
                "baseToken": {"address": fixture["mint_0"]},
                "quoteToken": {"address": fixture["mint_1"]},
                "labels": labels,
                "liquidity": {"usd": 10_000},
            }
        ]

    async def get(self, url, timeout):
        return FakeResponse(self.dex_pairs)

    async def post(self, url, json, timeout):
        method = json["method"]
        if method == "getProgramAccounts":
            self.gpa_calls += 1
            return FakeResponse({"result": []})
        if method == "getAccountInfo":
            address = json["params"][0]
            encoding = json["params"][1]["encoding"]
            if (
                address in (self.fixture["mint_0"], self.fixture["mint_1"])
                and encoding == "jsonParsed"
            ):
                decimals = (
                    self.fixture["vault_0_decimals"]
                    if address == self.fixture["mint_0"]
                    else self.fixture["vault_1_decimals"]
                )
                return FakeResponse(
                    {
                        "result": {
                            "value": {
                                "data": {
                                    "parsed": {
                                        "info": {
                                            "decimals": decimals,
                                            "supply": str(self.mint_supply),
                                        }
                                    }
                                }
                            }
                        }
                    }
                )
            if address == "curve-account" and encoding == "base64":
                return FakeResponse(
                    {
                        "result": {
                            "value": {
                                "owner": PUMP_PROGRAM_ID,
                                "data": [
                                    base64.b64encode(
                                        build_completed_curve()
                                    ).decode()
                                ],
                            }
                        }
                    }
                )
            if address == self.fixture["address"] and encoding == "base64":
                return FakeResponse(
                    {
                        "result": {
                            "value": {
                                "owner": self.pool_owner,
                                "data": [self.fixture["data_b64"]],
                            }
                        }
                    }
                )
            return FakeResponse({"result": {"value": None}})
        if method == "getMultipleAccounts":
            values = []
            for address in json["params"][0]:
                if address == self.fixture["vault_0"]:
                    values.append(
                        self._vault(
                            self.fixture["mint_0"],
                            self.fixture["vault_0_amount_raw"],
                            self.fixture["vault_0_decimals"],
                        )
                    )
                elif address == self.fixture["vault_1"]:
                    values.append(
                        self._vault(
                            self.fixture["mint_1"],
                            self.fixture["vault_1_amount_raw"],
                            self.fixture["vault_1_decimals"],
                        )
                    )
                else:
                    values.append(None)
            return FakeResponse({"result": {"value": values}})
        raise AssertionError(f"unexpected method {method}")

    @staticmethod
    def _vault(mint: str, amount: str, decimals: int) -> dict:
        return {
            "data": {
                "parsed": {
                    "info": {
                        "mint": mint,
                        "tokenAmount": {
                            "amount": str(amount),
                            "decimals": decimals,
                        },
                    }
                }
            }
        }


def expected_quote_reserves(fixture: dict) -> Decimal:
    return Decimal(int(fixture["vault_1_amount_raw"])) / (
        Decimal(10) ** fixture["vault_1_decimals"]
    )


def test_completed_curve_uses_raydium_clmm_pool():
    fixture = load_fixture("raydium_clmm")
    client = ConcentratedClient(fixture, dex_id="raydium", labels=["CLMM"])
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(fixture["mint_0"], client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == fixture["address"]
    assert state["bonding_curve_complete"] is True
    assert state["raw_reference"]["protocol"] == "raydium_clmm"
    assert state["raw_reference"]["pool_discovery"] == "dexscreener"
    assert state["price_sol"] == Decimal(
        fixture["expected_price_token1_per_token0"]
    )
    assert state["liquidity_sol"] == expected_quote_reserves(fixture) * 2
    assert state["raw_reference"]["sqrt_price_x64"] > 0
    assert source._pool_protocols[fixture["mint_0"]] == "raydium_clmm"


def test_completed_curve_uses_meteora_dlmm_pool():
    fixture = load_fixture("meteora_dlmm")
    client = ConcentratedClient(fixture, dex_id="meteora", labels=["DLMM"])
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(fixture["mint_0"], client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == fixture["address"]
    assert state["bonding_curve_complete"] is True
    assert state["raw_reference"]["protocol"] == "meteora_dlmm"
    assert state["price_sol"] == Decimal(
        fixture["expected_price_token1_per_token0"]
    )
    assert state["liquidity_sol"] == expected_quote_reserves(fixture) * 2
    assert state["raw_reference"]["active_id"] == fixture["active_id"]
    assert source._pool_protocols[fixture["mint_0"]] == "meteora_dlmm"


def test_completed_curve_uses_orca_whirlpool_pool():
    fixture = load_fixture("orca_whirlpool")
    client = ConcentratedClient(fixture, dex_id="orca", labels=["wp"])
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(fixture["mint_0"], client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == fixture["address"]
    assert state["bonding_curve_complete"] is True
    assert state["raw_reference"]["protocol"] == "orca_whirlpool"
    assert state["price_sol"] == Decimal(
        fixture["expected_price_token1_per_token0"]
    )
    assert state["liquidity_sol"] == expected_quote_reserves(fixture) * 2
    assert state["raw_reference"]["sqrt_price"] > 0
    assert source._pool_protocols[fixture["mint_0"]] == "orca_whirlpool"


def test_wrong_pool_owner_is_rejected_and_graduation_stays_unpriced():
    fixture = load_fixture("orca_whirlpool")
    client = ConcentratedClient(
        fixture,
        dex_id="orca",
        labels=["wp"],
        pool_owner=RAYDIUM_CLMM_PROGRAM_ID,
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(fixture["mint_0"], client, ["curve-account"])
    )

    assert state is not None
    assert state["source"] == "solana_graduated"
    assert state["bonding_curve_complete"] is True
    assert "price_sol" not in state


def test_second_mint_as_base_inverts_pool_price():
    fixture = load_fixture("orca_whirlpool")
    client = ConcentratedClient(fixture, dex_id="orca", labels=["wp"])
    source = OnChainTokenStateSource()
    mint = fixture["mint_1"]
    source._selected_pools[mint] = fixture["address"]
    source._pool_protocols[mint] = "orca_whirlpool"

    state = asyncio.run(source.get_state(mint, client))

    assert state is not None
    assert state["quote_mint"] == fixture["mint_0"]
    assert state["price_quote"] == Decimal(1) / Decimal(
        fixture["expected_price_token1_per_token0"]
    )
    assert "price_sol" not in state
