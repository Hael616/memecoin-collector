from decimal import Decimal

from app.config import PUMP_AMM_PROGRAM_ID, WSOL_MINT
from app.detection.amm_parser import (
    POOL_DISCRIMINATOR,
    amm_post_trade_state,
    decode_amm_pool,
    find_amm_pool_accounts,
)
from app.detection.base58 import base58_decode, base58_encode

BASE_MINT = "AhDD6unAYkm43KRS3X55KUcEupUQGctHoAWP1FJRLyXN"
POOL = "2vqbgb4gDGf7Jn4HMNHuTs5ohVyNBBHUMVzLiNcGUAsy"
BASE_VAULT = "ALNYooYjFUWESkTpeZKN6HU4heVQxbiiDfsy9kbFXC3a"
QUOTE_VAULT = "Hc6Pcphy8VbTpJQJTMuYtk7Xtsx8XzkKfsu48V69XPwd"


def build_pool_account(
    *,
    base_mint: str = BASE_MINT,
    quote_mint: str = WSOL_MINT,
    base_vault: str = BASE_VAULT,
    quote_vault: str = QUOTE_VAULT,
) -> bytes:
    # Current mainnet accounts are 301 bytes; the read fields end at 203.
    data = bytearray(301)
    data[:8] = POOL_DISCRIMINATOR
    data[43:75] = base58_decode(base_mint)
    data[75:107] = base58_decode(quote_mint)
    data[139:171] = base58_decode(base_vault)
    data[171:203] = base58_decode(quote_vault)
    return bytes(data)


def test_decode_amm_pool_reads_mints_and_vaults():
    pool = decode_amm_pool(build_pool_account())

    assert pool == {
        "base_mint": BASE_MINT,
        "quote_mint": WSOL_MINT,
        "base_vault": BASE_VAULT,
        "quote_vault": QUOTE_VAULT,
    }


def test_decode_amm_pool_rejects_other_accounts():
    assert decode_amm_pool(b"\x00" * 301) is None
    assert decode_amm_pool(build_pool_account()[:202]) is None


def test_find_amm_pool_accounts_in_inner_instruction():
    transaction = {
        "meta": {
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": PUMP_AMM_PROGRAM_ID,
                            "accounts": [
                                POOL,
                                "wallet",
                                "global-config",
                                BASE_MINT,
                                WSOL_MINT,
                                "user-base",
                                "user-quote",
                                BASE_VAULT,
                                QUOTE_VAULT,
                            ],
                        }
                    ]
                }
            ]
        }
    }

    accounts = find_amm_pool_accounts(transaction, BASE_MINT)

    assert accounts == {
        "pool": POOL,
        "base_mint": BASE_MINT,
        "quote_mint": WSOL_MINT,
        "base_vault": BASE_VAULT,
        "quote_vault": QUOTE_VAULT,
    }


def test_find_amm_pool_accounts_resolves_indexed_accounts():
    keys = [
        PUMP_AMM_PROGRAM_ID,
        POOL,
        "wallet",
        "global-config",
        BASE_MINT,
        WSOL_MINT,
        "user-base",
        "user-quote",
        BASE_VAULT,
        QUOTE_VAULT,
    ]
    transaction = {
        "transaction": {
            "message": {
                "accountKeys": keys,
                "instructions": [
                    {"programIdIndex": 0, "accounts": list(range(1, 10))}
                ],
            }
        }
    }

    accounts = find_amm_pool_accounts(transaction, BASE_MINT)

    assert accounts is not None
    assert accounts["pool"] == POOL
    assert accounts["base_vault"] == BASE_VAULT


def test_find_amm_pool_accounts_skips_other_mints():
    transaction = {
        "meta": {
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": PUMP_AMM_PROGRAM_ID,
                            "accounts": [
                                POOL,
                                "wallet",
                                "global-config",
                                "other-mint",
                                WSOL_MINT,
                                "user-base",
                                "user-quote",
                                BASE_VAULT,
                                QUOTE_VAULT,
                            ],
                        }
                    ]
                }
            ]
        }
    }

    assert find_amm_pool_accounts(transaction, BASE_MINT) is None


def test_amm_post_trade_state_prices_wsol_pool():
    transaction = {
        "meta": {
            "postTokenBalances": [
                {
                    "accountIndex": 0,
                    "uiTokenAmount": {
                        "amount": "1000000000000",
                        "decimals": 6,
                    },
                },
                {
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "2000000000", "decimals": 9},
                },
            ]
        },
        "transaction": {
            "message": {"accountKeys": [BASE_VAULT, QUOTE_VAULT]}
        },
    }
    pool = {
        "pool": POOL,
        "base_mint": BASE_MINT,
        "quote_mint": WSOL_MINT,
        "base_vault": BASE_VAULT,
        "quote_vault": QUOTE_VAULT,
    }

    state = amm_post_trade_state(transaction, pool)

    assert state is not None
    assert state["price_sol"] == Decimal("0.000002")
    assert state["liquidity_sol"] == Decimal("4")
    assert state["base_reserves"] == Decimal("1000000")
    assert state["quote_reserves"] == Decimal("2")


def test_amm_post_trade_state_rejects_non_wsol_pool():
    pool = {
        "pool": POOL,
        "base_mint": BASE_MINT,
        "quote_mint": "3NZ9JMVBmGAqocybic2c7LQCJScmgsAZ6vQqTDzcqmJh",
        "base_vault": BASE_VAULT,
        "quote_vault": QUOTE_VAULT,
    }

    assert amm_post_trade_state({}, pool) is None


def test_base58_round_trip_preserves_leading_zeros():
    value = b"\x00\x00hello"
    assert base58_decode(base58_encode(value)) == value
