import asyncio
import base64
import struct
from decimal import Decimal

from app.config import (
    PUMP_AMM_PROGRAM_ID,
    PUMP_PROGRAM_ID,
    RAYDIUM_AMM_PROGRAM_ID,
    RAYDIUM_CPMM_PROGRAM_ID,
    WSOL_MINT,
)
from app.detection.amm_parser import POOL_DISCRIMINATOR
from app.detection.base58 import base58_decode
from app.detection.raydium_amm import (
    COIN_MINT_OFFSET,
    COIN_VAULT_OFFSET,
    MIN_POOL_SIZE,
    PC_MINT_OFFSET,
    PC_VAULT_OFFSET,
)
from app.detection.raydium_cpmm import (
    MIN_POOL_SIZE as CPMM_MIN_POOL_SIZE,
)
from app.detection.raydium_cpmm import (
    TOKEN_0_MINT_OFFSET,
    TOKEN_0_VAULT_OFFSET,
    TOKEN_1_MINT_OFFSET,
    TOKEN_1_VAULT_OFFSET,
)
from app.sources.onchain import (
    LAMPORTS_PER_SOL,
    OnChainTokenStateSource,
    decode_bonding_curve,
)


def build_curve(
    *,
    virtual_token: int,
    virtual_sol: int,
    real_token: int = 0,
    real_sol: int = 0,
    supply: int,
    complete: bool = False,
) -> bytes:
    discriminator = b"\x00" * 8
    return discriminator + struct.pack(
        "<QQQQQ?",
        virtual_token,
        virtual_sol,
        real_token,
        real_sol,
        supply,
        complete,
    )


def test_initial_curve_converts_lamports_and_raw_tokens_to_sol_price():
    virtual_sol = 30_000_000_000
    virtual_token = 1_073_000_000 * 10**6
    supply = 1_000_000_000 * 10**6

    state = decode_bonding_curve(
        build_curve(
            virtual_token=virtual_token,
            virtual_sol=virtual_sol,
            supply=supply,
        ),
        token_decimals=6,
    )

    assert state is not None
    expected_price = Decimal("30") / Decimal("1073000000")
    assert state["price_sol"] == expected_price
    assert state["liquidity_sol"] == Decimal("60")
    assert state["market_cap_sol"] == Decimal("1000000000") * expected_price
    assert state["token_total_supply_ui"] == Decimal("1000000000")
    assert state["token_decimals"] == 6


def test_live_snapshot_price_is_not_1000x_too_high():
    virtual_sol = 38_811_437_712
    virtual_token = 829_394_681_845_104
    supply = 1_000_000_000 * 10**6

    state = decode_bonding_curve(
        build_curve(
            virtual_token=virtual_token,
            virtual_sol=virtual_sol,
            supply=supply,
        ),
        token_decimals=6,
    )

    assert state is not None
    expected_price = (
        Decimal(virtual_sol) / LAMPORTS_PER_SOL
    ) / (Decimal(virtual_token) / Decimal(10) ** 6)
    assert state["price_sol"] == expected_price
    assert state["market_cap_sol"] == Decimal("1000000000") * expected_price
    assert Decimal("4.6794e-8") < state["price_sol"] < Decimal("4.6796e-8")


def test_truncated_curve_data_is_rejected():
    assert decode_bonding_curve(b"\x00" * 48) is None


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeClient:
    """Serve the mint account as jsonParsed and curve accounts as base64."""

    def __init__(self, curve_accounts: dict[str, bytes], *, mint_supply: int):
        self.curve_accounts = curve_accounts
        self.mint_supply = mint_supply
        self.addresses: list[str] = []

    async def post(self, url, json, timeout):
        address = json["params"][0]
        self.addresses.append(address)
        if json["params"][1]["encoding"] == "jsonParsed":
            return _FakeResponse(
                {
                    "result": {
                        "value": {
                            "data": {
                                "parsed": {
                                    "info": {
                                        "decimals": 6,
                                        "supply": str(self.mint_supply),
                                    }
                                }
                            }
                        }
                    }
                }
            )
        data = self.curve_accounts.get(address)
        if data is None:
            return _FakeResponse({"result": {"value": None}})
        return _FakeResponse(
            {
                "result": {
                    "value": {
                        "owner": PUMP_PROGRAM_ID,
                        "data": [base64.b64encode(data).decode()],
                    }
                }
            }
        )


def test_curve_state_uses_mint_supply_when_curve_copy_is_zeroed():
    virtual_sol = 30_000_000_000
    virtual_token = 1_073_000_000 * 10**6
    curve = build_curve(
        virtual_token=virtual_token,
        virtual_sol=virtual_sol,
        supply=0,
    )
    client = _FakeClient({"curve": curve}, mint_supply=1_000_000_000 * 10**6)
    source = OnChainTokenStateSource()

    state = asyncio.run(source.get_state("mint", client, ["curve"]))

    assert state is not None
    expected_price = Decimal(virtual_sol) / LAMPORTS_PER_SOL / Decimal(
        virtual_token
    ) * Decimal(10) ** 6
    assert state["token_total_supply_ui"] == Decimal("1000000000")
    assert state["price_sol"] == expected_price
    assert state["market_cap_sol"] == Decimal("1000000000") * expected_price


def test_zeroed_curve_candidate_is_skipped():
    zeroed = build_curve(virtual_token=0, virtual_sol=0, supply=0)
    valid = build_curve(
        virtual_token=1_073_000_000 * 10**6,
        virtual_sol=30_000_000_000,
        supply=1_000_000_000 * 10**6,
    )
    client = _FakeClient(
        {"closed": zeroed, "live": valid},
        mint_supply=1_000_000_000 * 10**6,
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(source.get_state("mint", client, ["closed", "live"]))

    assert state is not None
    assert state["virtual_sol_reserves"] == 30_000_000_000
    assert source._selected_accounts["mint"] == "live"


AMM_BASE_MINT = "AhDD6unAYkm43KRS3X55KUcEupUQGctHoAWP1FJRLyXN"
AMM_POOL = "2vqbgb4gDGf7Jn4HMNHuTs5ohVyNBBHUMVzLiNcGUAsy"
AMM_BASE_VAULT = "ALNYooYjFUWESkTpeZKN6HU4heVQxbiiDfsy9kbFXC3a"
AMM_QUOTE_VAULT = "Hc6Pcphy8VbTpJQJTMuYtk7Xtsx8XzkKfsu48V69XPwd"


def build_pool_account(
    *, quote_mint: str = WSOL_MINT, virtual_quote_reserves: int = 0
) -> bytes:
    data = bytearray(301)
    data[:8] = POOL_DISCRIMINATOR
    data[43:75] = base58_decode(AMM_BASE_MINT)
    data[75:107] = base58_decode(quote_mint)
    data[139:171] = base58_decode(AMM_BASE_VAULT)
    data[171:203] = base58_decode(AMM_QUOTE_VAULT)
    struct.pack_into("<q", data, 245, virtual_quote_reserves)
    return bytes(data)


class _AmmClient:
    def __init__(
        self,
        *,
        quote_mint: str = WSOL_MINT,
        quote_decimals: int = 9,
        quote_amount: str = "2000000000",
        virtual_quote_reserves: int = 0,
        curve_address: str | None = None,
        curve_data: bytes | None = None,
        program_accounts: list[dict] | None = None,
        program_accounts_error: bool = False,
        dex_pairs: list[dict] | None = None,
    ):
        self.pool_data = build_pool_account(
            quote_mint=quote_mint,
            virtual_quote_reserves=virtual_quote_reserves,
        )
        self.mint_supply = 1_000_000_000 * 10**6
        self.quote_mint = quote_mint
        self.quote_decimals = quote_decimals
        self.quote_amount = quote_amount
        self.curve_address = curve_address
        self.curve_data = curve_data
        self.program_accounts = program_accounts or []
        self.program_accounts_error = program_accounts_error
        self.dex_pairs = dex_pairs or []
        self.gpa_calls = 0

    async def get(self, url, timeout):
        return _FakeResponse(self.dex_pairs)

    async def post(self, url, json, timeout):
        method = json["method"]
        if method == "getProgramAccounts":
            self.gpa_calls += 1
            if self.program_accounts_error:
                return _FakeResponse(
                    {"error": {"code": -32600, "message": "too many accounts"}}
                )
            return _FakeResponse({"result": self.program_accounts})

        if method == "getAccountInfo":
            address = json["params"][0]
            encoding = json["params"][1]["encoding"]
            if (
                self.curve_address is not None
                and address == self.curve_address
                and encoding == "base64"
            ):
                return _FakeResponse(
                    {
                        "result": {
                            "value": {
                                "owner": PUMP_PROGRAM_ID,
                                "data": [
                                    base64.b64encode(
                                        self.curve_data or b""
                                    ).decode()
                                ],
                            }
                        }
                    }
                )
            if address == AMM_BASE_MINT and encoding == "jsonParsed":
                return _FakeResponse(
                    {
                        "result": {
                            "value": {
                                "data": {
                                    "parsed": {
                                        "info": {
                                            "decimals": 6,
                                            "supply": str(self.mint_supply),
                                        }
                                    }
                                }
                            }
                        }
                    }
                )
            if address == AMM_POOL:
                return _FakeResponse(
                    {
                        "result": {
                            "value": {
                                "owner": PUMP_AMM_PROGRAM_ID,
                                "data": [
                                    base64.b64encode(self.pool_data).decode()
                                ],
                            }
                        }
                    }
                )
            return _FakeResponse({"result": {"value": None}})

        if method == "getMultipleAccounts":
            values = []
            for address in json["params"][0]:
                if address == AMM_BASE_VAULT:
                    values.append(
                        {
                            "data": {
                                "parsed": {
                                    "info": {
                                        "mint": AMM_BASE_MINT,
                                        "tokenAmount": {
                                            "amount": "1000000000000",
                                            "decimals": 6,
                                        },
                                    }
                                }
                            }
                        }
                    )
                elif address == AMM_QUOTE_VAULT:
                    values.append(
                        {
                            "data": {
                                "parsed": {
                                    "info": {
                                        "mint": self.quote_mint,
                                        "tokenAmount": {
                                            "amount": self.quote_amount,
                                            "decimals": self.quote_decimals,
                                        },
                                    }
                                }
                            }
                        }
                    )
                else:
                    values.append(None)
            return _FakeResponse({"result": {"value": values}})

        raise AssertionError(f"unexpected method {method}")


def test_amm_pool_state_uses_vault_reserves():
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(
            AMM_BASE_MINT, _AmmClient(), [], pool_address=AMM_POOL
        )
    )

    assert state is not None
    assert state["price_sol"] == Decimal("0.000002")
    assert state["liquidity_sol"] == Decimal("4")
    assert state["market_cap_sol"] == Decimal("2000")
    assert state["source"] == "solana"
    assert source._selected_pools[AMM_BASE_MINT] == AMM_POOL


def test_amm_pool_state_prices_non_wsol_quote_in_quote_units():
    quote_mint = "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh"
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(
            AMM_BASE_MINT,
            _AmmClient(
                quote_mint=quote_mint,
                quote_decimals=8,
                quote_amount="200000000",
            ),
            [],
            pool_address=AMM_POOL,
        )
    )

    assert state is not None
    assert state["price_quote"] == Decimal("0.000002")
    assert state["quote_mint"] == quote_mint
    assert state["liquidity_quote"] == Decimal("4")
    assert "price_sol" not in state
    assert state["token_total_supply_ui"] == Decimal("1000000000")
    assert "market_cap_sol" not in state
    assert source._selected_pools[AMM_BASE_MINT] == AMM_POOL


def test_amm_pool_state_applies_virtual_quote_reserves():
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(
            AMM_BASE_MINT,
            _AmmClient(
                quote_mint="3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh",
                quote_decimals=8,
                quote_amount="200000000",
                virtual_quote_reserves=100000000,
            ),
            [],
            pool_address=AMM_POOL,
        )
    )

    assert state is not None
    assert state["effective_quote_reserves"] == Decimal("3")
    assert state["price_quote"] == Decimal("0.000003")
    assert state["liquidity_quote"] == Decimal("6")


def build_completed_curve() -> bytes:
    return build_curve(
        virtual_token=1_073_000_000 * 10**6,
        virtual_sol=30_000_000_000,
        supply=1_000_000_000 * 10**6,
        complete=True,
    )


def test_completed_curve_switches_to_pump_amm_pool():
    client = _AmmClient(
        curve_address="curve-account",
        curve_data=build_completed_curve(),
        program_accounts=[
            {
                "pubkey": AMM_POOL,
                "account": {"owner": PUMP_AMM_PROGRAM_ID},
            }
        ],
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(AMM_BASE_MINT, client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == AMM_POOL
    assert state["bonding_curve_complete"] is True
    assert state["price_sol"] == Decimal("0.000002")
    assert state["token_total_supply_ui"] == Decimal("1000000000")


def test_completed_curve_without_pool_does_not_use_curve_price():
    client = _AmmClient(
        curve_address="curve-account",
        curve_data=build_completed_curve(),
        program_accounts=[],
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(AMM_BASE_MINT, client, ["curve-account"])
    )

    assert state is not None
    assert state["bonding_curve_complete"] is True
    assert state["source"] == "solana_graduated"
    assert "price_sol" not in state
    assert "liquidity_sol" not in state
    assert state["token_total_supply_ui"] == Decimal("1000000000")
    assert client.gpa_calls == 2

    # Negative lookup is cached briefly; a second refresh must not re-query.
    asyncio.run(source.get_state(AMM_BASE_MINT, client))
    assert client.gpa_calls == 2


def test_completed_curve_uses_dexscreener_pool_discovery():
    client = _AmmClient(
        curve_address="curve-account",
        curve_data=build_completed_curve(),
        program_accounts_error=True,
        dex_pairs=[
            {
                "dexId": "pumpswap",
                "pairAddress": AMM_POOL,
                "liquidity": {"usd": 10_000},
            }
        ],
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(AMM_BASE_MINT, client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == AMM_POOL
    assert state["price_sol"] == Decimal("0.000002")
    assert state["raw_reference"]["pool_discovery"] == "dexscreener"
    assert client.gpa_calls == 1

    # The failed getProgramAccounts capability is remembered.
    asyncio.run(source.get_state(AMM_BASE_MINT, client))
    assert client.gpa_calls == 1


RAYDIUM_POOL = "raydium-pool"


def build_raydium_pool() -> bytes:
    data = bytearray(MIN_POOL_SIZE)
    data[COIN_VAULT_OFFSET : COIN_VAULT_OFFSET + 32] = base58_decode(
        AMM_BASE_VAULT
    )
    data[PC_VAULT_OFFSET : PC_VAULT_OFFSET + 32] = base58_decode(
        AMM_QUOTE_VAULT
    )
    data[COIN_MINT_OFFSET : COIN_MINT_OFFSET + 32] = base58_decode(
        AMM_BASE_MINT
    )
    data[PC_MINT_OFFSET : PC_MINT_OFFSET + 32] = base58_decode(WSOL_MINT)
    return bytes(data)


class _RaydiumClient:
    def __init__(
        self,
        *,
        pool_owner: str = RAYDIUM_AMM_PROGRAM_ID,
        pool_data: bytes | None = None,
    ):
        self.pool_data = pool_data or build_raydium_pool()
        self.pool_owner = pool_owner
        self.mint_supply = 1_000_000_000 * 10**6
        self.gpa_calls = 0
        self.dex_pairs = [
            {
                "dexId": "raydium",
                "pairAddress": RAYDIUM_POOL,
                "baseToken": {"address": AMM_BASE_MINT},
                "quoteToken": {"address": WSOL_MINT},
                "liquidity": {"usd": 10_000},
            }
        ]

    async def get(self, url, timeout):
        return _FakeResponse(self.dex_pairs)

    async def post(self, url, json, timeout):
        method = json["method"]
        if method == "getProgramAccounts":
            self.gpa_calls += 1
            return _FakeResponse({"result": []})
        if method == "getAccountInfo":
            address = json["params"][0]
            encoding = json["params"][1]["encoding"]
            if address == AMM_BASE_MINT and encoding == "jsonParsed":
                return _FakeResponse(
                    {
                        "result": {
                            "value": {
                                "data": {
                                    "parsed": {
                                        "info": {
                                            "decimals": 6,
                                            "supply": str(self.mint_supply),
                                        }
                                    }
                                }
                            }
                        }
                    }
                )
            if address == "curve-account" and encoding == "base64":
                return _FakeResponse(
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
            if address == RAYDIUM_POOL:
                return _FakeResponse(
                    {
                        "result": {
                            "value": {
                                "owner": self.pool_owner,
                                "data": [
                                    base64.b64encode(self.pool_data).decode()
                                ],
                            }
                        }
                    }
                )
            return _FakeResponse({"result": {"value": None}})
        if method == "getMultipleAccounts":
            values = []
            for address in json["params"][0]:
                if address == AMM_BASE_VAULT:
                    values.append(
                        {
                            "data": {
                                "parsed": {
                                    "info": {
                                        "mint": AMM_BASE_MINT,
                                        "tokenAmount": {
                                            "amount": "1000000000000",
                                            "decimals": 6,
                                        },
                                    }
                                }
                            }
                        }
                    )
                elif address == AMM_QUOTE_VAULT:
                    values.append(
                        {
                            "data": {
                                "parsed": {
                                    "info": {
                                        "mint": WSOL_MINT,
                                        "tokenAmount": {
                                            "amount": "2000000000",
                                            "decimals": 9,
                                        },
                                    }
                                }
                            }
                        }
                    )
                else:
                    values.append(None)
            return _FakeResponse({"result": {"value": values}})
        raise AssertionError(f"unexpected method {method}")


def test_completed_curve_falls_back_to_raydium_amm_pool():
    client = _RaydiumClient()
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(AMM_BASE_MINT, client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == RAYDIUM_POOL
    assert state["bonding_curve_complete"] is True
    assert state["price_sol"] == Decimal("0.000002")
    assert state["liquidity_sol"] == Decimal("4")
    assert state["raw_reference"]["protocol"] == "raydium_amm"
    assert source._pool_protocols[AMM_BASE_MINT] == "raydium_amm"


def test_direct_dex_state_discovers_pool_without_curve_candidate():
    client = _RaydiumClient()
    source = OnChainTokenStateSource()

    state = asyncio.run(source.get_state(AMM_BASE_MINT, client, []))

    assert state is not None
    assert state["amm_pool"] == RAYDIUM_POOL
    assert state["price_sol"] == Decimal("0.000002")
    assert state["liquidity_sol"] == Decimal("4")
    assert state["raw_reference"]["protocol"] == "raydium_amm"
    assert "bonding_curve_complete" not in state
    assert source._pool_protocols[AMM_BASE_MINT] == "raydium_amm"


def build_cpmm_pool() -> bytes:
    data = bytearray(CPMM_MIN_POOL_SIZE)
    data[TOKEN_0_VAULT_OFFSET : TOKEN_0_VAULT_OFFSET + 32] = base58_decode(
        AMM_BASE_VAULT
    )
    data[TOKEN_1_VAULT_OFFSET : TOKEN_1_VAULT_OFFSET + 32] = base58_decode(
        AMM_QUOTE_VAULT
    )
    data[TOKEN_0_MINT_OFFSET : TOKEN_0_MINT_OFFSET + 32] = base58_decode(
        AMM_BASE_MINT
    )
    data[TOKEN_1_MINT_OFFSET : TOKEN_1_MINT_OFFSET + 32] = base58_decode(
        WSOL_MINT
    )
    return bytes(data)


def test_completed_curve_falls_back_to_raydium_cpmm_pool():
    client = _RaydiumClient(
        pool_owner=RAYDIUM_CPMM_PROGRAM_ID,
        pool_data=build_cpmm_pool(),
    )
    source = OnChainTokenStateSource()

    state = asyncio.run(
        source.get_state(AMM_BASE_MINT, client, ["curve-account"])
    )

    assert state is not None
    assert state["amm_pool"] == RAYDIUM_POOL
    assert state["bonding_curve_complete"] is True
    assert state["price_sol"] == Decimal("0.000002")
    assert state["liquidity_sol"] == Decimal("4")
    assert state["raw_reference"]["protocol"] == "raydium_cpmm"
    assert source._pool_protocols[AMM_BASE_MINT] == "raydium_cpmm"
