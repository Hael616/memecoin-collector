import struct
from decimal import Decimal

from app.sources.onchain import LAMPORTS_PER_SOL, decode_bonding_curve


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
