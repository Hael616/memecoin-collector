import base64

from app.detection.sol_parser import (
    decode_u64_at_offset,
    get_pumpfun_trade,
    get_trade_summary,
    _get_trade_direction,
)

RAW_INSTRUCTION_BYTES = bytes.fromhex(
    "c2ab1c46684d5b2f008c8647000000003e74b14b71150000"
)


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


def test_amm_buy_with_wrapped_sol_transfer_checked_is_detected():
    wallet = "wallet123"
    mint = "mint123"
    amm_program_id = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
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
                        }
                    ]
                }
            ],
            "postTokenBalances": [
                {
                    "owner": wallet,
                    "mint": mint,
                    "accountIndex": 1,
                    "uiTokenAmount": {"amount": "350000", "decimals": 6},
                }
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
            "accountKeys": [amm_program_id],
            "instructions": [{"programId": amm_program_id}],
        },
    }

    summary = get_trade_summary(transaction, wallet, signature="amm-buy123")

    assert summary is not None
    assert summary["side"] == "buy"
    assert summary["sol_amount"] == 0.1
    assert summary["token_amount"] == 0.25
    assert summary["token_decimals"] == 6
