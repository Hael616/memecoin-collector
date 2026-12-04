import base64
import struct
from decimal import Decimal

from app.detection.pump_event import (
    TRADE_EVENT_DISCRIMINATOR,
    parse_trade_events,
    trade_event_state,
)

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58decode(value: str) -> bytes:
    number = 0
    for character in value:
        number = number * 58 + ALPHABET.index(character)
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    padding = len(value) - len(value.lstrip("1"))
    return b"\x00" * padding + raw


def build_trade_event(
    *,
    mint: str,
    user: str,
    sol_amount: int,
    token_amount: int,
    is_buy: bool,
    virtual_sol: int,
    virtual_token: int,
    real_sol: int,
    real_token: int,
    fee: int,
    creator_fee: int,
    fee_bps: int = 95,
    creator_fee_bps: int = 30,
) -> bytes:
    return (
        TRADE_EVENT_DISCRIMINATOR
        + b58decode(mint)
        + struct.pack("<QQ", sol_amount, token_amount)
        + bytes([1 if is_buy else 0])
        + b58decode(user)
        + struct.pack("<q", 1710000000)
        + struct.pack("<QQQQ", virtual_sol, virtual_token, real_sol, real_token)
        + b58decode("BWNNnhN6id5j71h5wfkzmXjnV2fgF9zA61FqGJJjnakw")
        + struct.pack("<QQ", fee_bps, fee)
        + b58decode("2Nt9j33RrSiCoRMkvHhNuXJhYDNBuJNzT2ptvspsdaWT")
        + struct.pack("<QQ", creator_fee_bps, creator_fee)
    )


def test_parse_trade_event_extracts_reserves_and_fees():
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    raw = build_trade_event(
        mint=mint,
        user=wallet,
        sol_amount=9_876_542,
        token_amount=27_353_737_237,
        is_buy=True,
        virtual_sol=107_813_832_500,
        virtual_token=298_570_226_606_079,
        real_sol=77_813_832_500,
        real_token=18_670_226_606_079,
        fee=93_828,
        creator_fee=29_630,
    )

    events = parse_trade_events(
        ["Program data: " + base64.b64encode(raw).decode("ascii")]
    )

    assert len(events) == 1
    event = events[0]
    assert event.mint == mint
    assert event.user == wallet
    assert event.is_buy is True
    assert event.sol_amount == 9_876_542
    assert event.token_amount == 27_353_737_237
    assert event.fee == 93_828
    assert event.creator_fee == 29_630


def test_trade_event_state_uses_post_trade_reserves():
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    event = parse_trade_events(
        [
            "Program data: "
            + base64.b64encode(
                build_trade_event(
                    mint=mint,
                    user=wallet,
                    sol_amount=9_876_542,
                    token_amount=27_353_737_237,
                    is_buy=True,
                    virtual_sol=107_813_832_500,
                    virtual_token=298_570_226_606_079,
                    real_sol=77_813_832_500,
                    real_token=18_670_226_606_079,
                    fee=93_828,
                    creator_fee=29_630,
                )
            ).decode("ascii")
        ]
    )[0]

    state = trade_event_state(event, token_decimals=6)

    assert state["virtual_sol_reserves"] == 107_813_832_500
    assert state["virtual_token_reserves"] == 298_570_226_606_079
    assert state["price_sol"] == Decimal("107.8138325") / Decimal(
        "298570226.606079"
    )
    assert state["liquidity_sol"] == Decimal("215.627665")
