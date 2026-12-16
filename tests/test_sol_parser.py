import base64
import struct
from decimal import Decimal

from app.detection.sol_parser import (
    _get_trade_direction,
    decode_u64_at_offset,
    get_pumpfun_trade,
    get_trade_summary,
)

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
RAW_INSTRUCTION_BYTES = bytes.fromhex(
    "c2ab1c46684d5b2f008c8647000000003e74b14b71150000"
)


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
) -> str:
    raw = (
        bytes.fromhex("bddb7fd34ee661ee")
        + b58decode(mint)
        + struct.pack("<QQ", sol_amount, token_amount)
        + bytes([1 if is_buy else 0])
        + b58decode(user)
        + struct.pack("<q", 1710000000)
        + struct.pack("<QQQQ", virtual_sol, virtual_token, real_sol, real_token)
        + b58decode("BWNNnhN6id5j71h5wfkzmXjnV2fgF9zA61FqGJJjnakw")
        + struct.pack("<QQ", 95, fee)
        + b58decode("2Nt9j33RrSiCoRMkvHhNuXJhYDNBuJNzT2ptvspsdaWT")
        + struct.pack("<QQ", 30, creator_fee)
    )
    return "Program data: " + base64.b64encode(raw).decode("ascii")


def test_decode_pumpfun_quote_amount_at_offset_8():
    assert decode_u64_at_offset(RAW_INSTRUCTION_BYTES, 8) == 1_200_000_000


def test_trade_direction_uses_last_trade_instruction():
    logs = [
        "Program log: Instruction: BuyExactQuoteInV2",
        "Program log: Instruction: SellV2",
    ]

    assert _get_trade_direction(logs) == "sell"


def test_sell_summary_uses_wallet_balance_delta_when_wrapped_sol_is_closed():
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    transaction = {
        "blockTime": 1710000000,
        "meta": {
            "fee": 5000,
            "preBalances": [1_000_000_000],
            "postBalances": [1_100_000_000],
            "logMessages": ["Program log: Instruction: SellV2"],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "1000000", "decimals": 6},
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "0", "decimals": 6},
                }
            ],
        },
        "transaction": {"message": {"accountKeys": [{"pubkey": wallet}]}},
    }

    summary = get_trade_summary(transaction, wallet, signature="sell123")

    assert summary is not None
    assert summary["side"] == "sell"
    assert summary["sol_amount"] == 0.100005
    assert summary["token_amount"] == -1.0
    assert summary["token_decimals"] == 6


def test_get_pumpfun_trade_identifies_real_quote_amount_from_instruction_data():
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    pump_program_id = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

    transaction = {
        "meta": {
            "logMessages": [
                "Program 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P invoke [1]",
                "Program log: Instruction: BuyExactQuoteInV2",
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transfer",
                                "info": {
                                    "source": wallet,
                                    "destination": "pumpfun-target",
                                    "lamports": 1_200_000_000,
                                },
                            }
                        }
                    ]
                },
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transfer",
                                "info": {
                                    "source": wallet,
                                    "destination": "fee-account",
                                    "lamports": 5_000,
                                },
                            }
                        }
                    ]
                },
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "1000000000", "decimals": 9},
                }
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "0", "decimals": 9},
                }
            ],
        },
        "message": {
            "accountKeys": [
                wallet,
                "system-program",
                "mint-authority",
                pump_program_id,
                "bonding-curve",
                "token-account",
            ],
            "instructions": [
                {
                    "programIdIndex": 3,
                    "data": base64.b64encode(RAW_INSTRUCTION_BYTES).decode("ascii"),
                }
            ],
        },
    }

    result = get_pumpfun_trade(transaction, wallet)

    assert result is not None
    assert result["direction"] == "buy"
    assert result["token_mint"] == mint
    assert result["quote_lamports"] == 1_200_000_000
    assert result["quote_sol"] == "1.2"
    assert result["other_sol_movements"] == [
        {
            "source": wallet,
            "destination": "fee-account",
            "lamports": 5_000,
            "sol": "0.000005",
        }
    ]
    assert result["all_wallet_sol_movements"] == [
        {
            "source": wallet,
            "destination": "pumpfun-target",
            "lamports": 1_200_000_000,
            "sol": "1.2",
        },
        {
            "source": wallet,
            "destination": "fee-account",
            "lamports": 5_000,
            "sol": "0.000005",
        },
    ]


def test_trade_summary_matches_public_contract():
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    pump_program_id = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

    transaction = {
        "blockTime": 1710000000,
        "meta": {
            "logMessages": [
                "Program 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P invoke [1]",
                "Program log: Instruction: BuyExactQuoteInV2",
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transfer",
                                "info": {
                                    "source": wallet,
                                    "destination": "pumpfun-target",
                                    "lamports": 1_200_000_000,
                                },
                            }
                        }
                    ]
                },
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transfer",
                                "info": {
                                    "source": wallet,
                                    "destination": "fee-account",
                                    "lamports": 5_000,
                                },
                            }
                        }
                    ]
                },
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "1000000000", "decimals": 9},
                }
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "0", "decimals": 9},
                }
            ],
        },
        "message": {
            "accountKeys": [
                wallet,
                "system-program",
                "mint-authority",
                pump_program_id,
                "bonding-curve",
                "token-account",
            ],
            "instructions": [
                {
                    "programIdIndex": 3,
                    "data": base64.b64encode(RAW_INSTRUCTION_BYTES).decode("ascii"),
                }
            ],
        },
    }

    summary = get_trade_summary(transaction, wallet, signature="sig123")

    assert summary is not None
    assert summary["signature"] == "sig123"
    assert summary["timestamp"] == 1710000000
    assert summary["wallet"] == wallet
    assert summary["side"] == "buy"
    assert summary["mint"] == mint
    assert summary["sol_amount"] == 1.2
    assert summary["token_amount"] == 1.0
    assert summary["token_decimals"] == 9
    assert summary["program"] == "pump.fun"


def test_buy_uses_trade_event_for_gross_fee_and_post_trade_state():
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    transaction = {
        "blockTime": 1710000000,
        "meta": {
            "fee": 45_000,
            "logMessages": [
                "Program log: Instruction: BuyExactQuoteInV2",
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
                ),
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "0", "decimals": 6},
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {
                        "amount": "27353737237",
                        "decimals": 6,
                    },
                }
            ],
        },
        "message": {"accountKeys": [wallet]},
    }

    summary = get_trade_summary(transaction, wallet, signature="event-buy")

    assert summary is not None
    assert summary["sol_amount"] == 0.009876542
    assert summary["gross_sol"] == 0.01
    assert summary["fee_sol"] == 0.000123458
    assert summary["net_sol"] == 0.009876542
    assert summary["tx_fee_sol"] == 0.000045
    assert summary["post_trade_state"]["price_sol"] == (
        summary["post_trade_state"]["virtual_sol_reserves_sol"]
        / summary["post_trade_state"]["virtual_token_reserves_ui"]
    )


def test_sell_uses_trade_event_for_gross_sell_and_net_wallet_proceeds():
    wallet = "D5M2pW1sZ9fQGcXh6u4L2rBwNn8YJ3VtkbCzE7F4mKpA"
    mint = "3J8Kc7vN3vCkz3VQ8WjXQnQm8S9GaTdH1qD7GkCx8u9X"
    transaction = {
        "blockTime": 1710000016,
        "meta": {
            "fee": 45_000,
            "logMessages": [
                "Program log: Instruction: SellV2",
                build_trade_event(
                    mint=mint,
                    user=wallet,
                    sol_amount=9_911_375,
                    token_amount=27_353_737_237,
                    is_buy=False,
                    virtual_sol=107_993_892_662,
                    virtual_token=298_072_415_253_142,
                    real_sol=77_993_892_662,
                    real_token=18_172_415_253_142,
                    fee=94_159,
                    creator_fee=29_735,
                ),
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {
                        "amount": "27353737237",
                        "decimals": 6,
                    },
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "0", "decimals": 6},
                }
            ],
        },
        "message": {"accountKeys": [wallet]},
    }

    summary = get_trade_summary(transaction, wallet, signature="event-sell")

    assert summary is not None
    assert summary["sol_amount"] == 0.009911375
    assert summary["gross_sol"] == 0.009911375
    assert summary["fee_sol"] == 0.000123894
    assert summary["net_sol"] == 0.009787481
    assert summary["tx_fee_sol"] == 0.000045


def test_amm_non_wsol_buy_returns_quote_denominated_post_state():
    wallet = "wallet123"
    mint = "mint123"
    quote = "quote-mint"
    amm_program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
    pool = "pool-account"
    base_vault = "base-vault"
    quote_vault = "quote-vault"
    transaction = {
        "meta": {
            "logMessages": [
                f"Program {amm_program_id} invoke [1]",
                "Program log: Instruction: BuyExactQuoteIn",
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transferChecked",
                                "info": {
                                    "authority": wallet,
                                    "source": "wsol-account",
                                    "destination": "fee-account",
                                    "mint": "So11111111111111111111111111111111111111112",
                                    "tokenAmount": {
                                        "amount": "100000000",
                                        "decimals": 9,
                                    },
                                },
                            }
                        },
                        {
                            "programId": amm_program_id,
                            "accounts": [
                                pool,
                                wallet,
                                "global-config",
                                mint,
                                quote,
                                "user-base",
                                "user-quote",
                                base_vault,
                                quote_vault,
                            ],
                        },
                    ]
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "350000", "decimals": 6},
                },
                {
                    "owner": "pool-authority",
                    "mint": mint,
                    "accountIndex": 2,
                    "uiTokenAmount": {
                        "amount": str(1_000_000 * 10**6),
                        "decimals": 6,
                    },
                },
                {
                    "owner": "pool-authority",
                    "mint": quote,
                    "accountIndex": 3,
                    "uiTokenAmount": {"amount": "200000000", "decimals": 8},
                },
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "100000", "decimals": 6},
                }
            ],
        },
        "message": {
            "accountKeys": [
                amm_program_id,
                "wallet-token-account",
                base_vault,
                quote_vault,
            ],
            "instructions": [{"programId": amm_program_id}],
        },
    }

    summary = get_trade_summary(transaction, wallet, signature="amm-non-wsol")

    assert summary is not None
    assert summary["program"] == "pump_amm"
    assert summary["pool_address"] == pool
    state = summary["post_trade_state"]
    assert state["price_quote"] == Decimal("0.000002")
    assert state["quote_mint"] == quote
    assert state["liquidity_quote"] == Decimal("4")
    assert "price_sol" not in state


def test_amm_buy_with_wrapped_sol_transfer_checked_is_detected():
    wallet = "wallet123"
    mint = "mint123"
    amm_program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
    wsol = "So11111111111111111111111111111111111111112"
    pool = "pool-account"
    base_vault = "base-vault"
    quote_vault = "quote-vault"
    base_raw = 1_000_000 * 10**6
    quote_raw = 2 * 10**9
    quote_pre = 1_900_000_000
    transaction = {
        "meta": {
            "logMessages": [
                f"Program {amm_program_id} invoke [1]",
                "Program log: Instruction: BuyExactQuoteIn",
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transferChecked",
                                "info": {
                                    "authority": wallet,
                                    "source": "wsol-account",
                                    "destination": "fee-account",
                                    "mint": wsol,
                                    "tokenAmount": {
                                        "amount": "100000000",
                                        "decimals": 9,
                                    },
                                },
                            }
                        },
                        {
                            "programId": amm_program_id,
                            "accounts": [
                                pool,
                                wallet,
                                "global-config",
                                mint,
                                wsol,
                                "user-base",
                                "user-quote",
                                base_vault,
                                quote_vault,
                            ],
                        },
                    ]
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "350000", "decimals": 6},
                },
                {
                    "owner": "pool-authority",
                    "mint": mint,
                    "accountIndex": 2,
                    "uiTokenAmount": {"amount": str(base_raw), "decimals": 6},
                },
                {
                    "owner": "pool-authority",
                    "mint": wsol,
                    "accountIndex": 3,
                    "uiTokenAmount": {"amount": str(quote_raw), "decimals": 9},
                },
            ],
            "preTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "100000", "decimals": 6},
                },
                {
                    "owner": "pool-authority",
                    "mint": mint,
                    "accountIndex": 2,
                    "uiTokenAmount": {"amount": str(base_raw), "decimals": 6},
                },
                {
                    "owner": "pool-authority",
                    "mint": wsol,
                    "accountIndex": 3,
                    "uiTokenAmount": {"amount": str(quote_pre), "decimals": 9},
                },
            ],
        },
        "message": {
            "accountKeys": [
                amm_program_id,
                "wallet-token-account",
                base_vault,
                quote_vault,
            ],
            "instructions": [{"programId": amm_program_id}],
        },
    }

    summary = get_trade_summary(transaction, wallet, signature="amm-buy123")

    assert summary is not None
    assert summary["side"] == "buy"
    assert summary["sol_amount"] == 0.1
    assert summary["token_amount"] == 0.25
    assert summary["token_decimals"] == 6
    assert summary["program"] == "pump_amm"
    assert summary["pool_address"] == pool
    assert summary["post_trade_state"]["price_sol"] == Decimal("0.000002")
    assert summary["post_trade_state"]["liquidity_sol"] == Decimal("4")


def test_pumpfun_buy_reconstructs_ownerless_token_account_from_creation():
    wallet = "ownerless-wallet"
    mint = "ownerless-mint"
    transaction = {
        "blockTime": 1_710_000_000,
        "meta": {
            "logMessages": ["Program log: Instruction: BuyV2"],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "parsed": {
                                "type": "transfer",
                                "info": {
                                    "source": wallet,
                                    "destination": "curve-account",
                                    "lamports": 1_200_000_000,
                                },
                            }
                        }
                    ]
                }
            ],
            "postTokenBalances": [
                {
                    "mint": mint,
                    "accountIndex": 4,
                    "uiTokenAmount": {
                        "amount": "1000000000",
                        "decimals": 6,
                    },
                }
            ],
            "preTokenBalances": [],
        },
        "message": {
            "accountKeys": [
                wallet,
                "pump-program",
                "curve-account",
                "fee-account",
                "wallet-token-account",
            ],
            "instructions": [
                {
                    "programId": "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
                    "parsed": {
                        "type": "createIdempotent",
                        "info": {
                            "account": "wallet-token-account",
                            "mint": mint,
                            "wallet": wallet,
                        },
                    },
                }
            ],
        },
    }

    summary = get_trade_summary(transaction, wallet, signature="pump-route")

    assert summary is not None
    assert summary["side"] == "buy"
    assert summary["mint"] == mint
    assert summary["sol_amount"] == 1.2
    assert summary["token_amount"] == 1000.0
    assert summary["token_decimals"] == 6
