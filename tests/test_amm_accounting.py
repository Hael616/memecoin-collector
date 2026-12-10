import struct

import pytest

from app.config import PUMP_AMM_PROGRAM_ID, WSOL_MINT
from app.detection.base58 import base58_encode
from app.detection.sol_parser import get_trade_summary

WALLET = "wallet123"
MINT = "mint123"
POOL = "pool-account"
BASE_VAULT = "base-vault"
QUOTE_VAULT = "quote-vault"
USER_WSOL = "user-wsol"
FEE_ACCOUNT = "fee-account"
BUY_EXACT_QUOTE_IN_V2 = bytes([194, 171, 28, 70, 104, 77, 91, 47])


def build_transaction(direction: str):
    buy = direction == "buy"
    pre_quote = 10_000_000_000 if buy else 15_867_620_561
    post_quote = 15_867_620_561 if buy else 10_918_714_034
    pre_wallet_tokens = 100_000 if buy else 350_000
    post_wallet_tokens = 350_000 if buy else 100_000

    amm_data = (
        base58_encode(
            BUY_EXACT_QUOTE_IN_V2 + struct.pack("<QQ", 5_894_692_482, 0)
        )
        if buy
        else base58_encode(b"\x00" * 8)
    )

    transfers = (
        [
            {
                "parsed": {
                    "type": "transferChecked",
                    "info": {
                        "source": USER_WSOL,
                        "destination": QUOTE_VAULT,
                        "mint": WSOL_MINT,
                        "tokenAmount": {"amount": "5867620561", "decimals": 9},
                    },
                }
            },
            {
                "parsed": {
                    "type": "transferChecked",
                    "info": {
                        "source": USER_WSOL,
                        "destination": FEE_ACCOUNT,
                        "mint": WSOL_MINT,
                        "tokenAmount": {"amount": "27071921", "decimals": 9},
                    },
                }
            },
        ]
        if buy
        else [
            {
                "parsed": {
                    "type": "transferChecked",
                    "info": {
                        "source": QUOTE_VAULT,
                        "destination": USER_WSOL,
                        "mint": WSOL_MINT,
                        "tokenAmount": {"amount": "4925712035", "decimals": 9},
                    },
                }
            },
            {
                "parsed": {
                    "type": "transferChecked",
                    "info": {
                        "source": QUOTE_VAULT,
                        "destination": FEE_ACCOUNT,
                        "mint": WSOL_MINT,
                        "tokenAmount": {"amount": "23194492", "decimals": 9},
                    },
                }
            },
        ]
    )

    instruction = "BuyExactQuoteInV2" if buy else "SellV2"
    return {
        "meta": {
            "fee": 45000,
            "logMessages": [
                f"Program {PUMP_AMM_PROGRAM_ID} invoke [1]",
                f"Program log: Instruction: {instruction}",
            ],
            "innerInstructions": [
                {
                    "instructions": [
                        {
                            "programId": PUMP_AMM_PROGRAM_ID,
                            "accounts": [
                                POOL,
                                WALLET,
                                "global-config",
                                MINT,
                                WSOL_MINT,
                                "user-base",
                                "user-quote",
                                BASE_VAULT,
                                QUOTE_VAULT,
                            ],
                            "data": amm_data,
                        },
                        *transfers,
                    ]
                }
            ],
            "preTokenBalances": [
                {
                    "owner": WALLET,
                    "mint": MINT,
                    "accountIndex": 1,
                    "uiTokenAmount": {
                        "amount": str(pre_wallet_tokens),
                        "decimals": 6,
                    },
                },
                {
                    "owner": "pool-authority",
                    "mint": MINT,
                    "accountIndex": 2,
                    "uiTokenAmount": {
                        "amount": "1000000000000",
                        "decimals": 6,
                    },
                },
                {
                    "owner": "pool-authority",
                    "mint": WSOL_MINT,
                    "accountIndex": 3,
                    "uiTokenAmount": {
                        "amount": str(pre_quote),
                        "decimals": 9,
                    },
                },
            ],
            "postTokenBalances": [
                {
                    "owner": WALLET,
                    "mint": MINT,
                    "accountIndex": 1,
                    "uiTokenAmount": {
                        "amount": str(post_wallet_tokens),
                        "decimals": 6,
                    },
                },
                {
                    "owner": "pool-authority",
                    "mint": MINT,
                    "accountIndex": 2,
                    "uiTokenAmount": {
                        "amount": "999999700000",
                        "decimals": 6,
                    },
                },
                {
                    "owner": "pool-authority",
                    "mint": WSOL_MINT,
                    "accountIndex": 3,
                    "uiTokenAmount": {
                        "amount": str(post_quote),
                        "decimals": 9,
                    },
                },
            ],
        },
        "message": {
            "accountKeys": [
                PUMP_AMM_PROGRAM_ID,
                "wallet-token-account",
                BASE_VAULT,
                QUOTE_VAULT,
                USER_WSOL,
                FEE_ACCOUNT,
            ],
            "instructions": [{"programId": PUMP_AMM_PROGRAM_ID}],
        },
    }


def test_amm_wsol_buy_uses_pool_vault_flow():
    summary = get_trade_summary(
        build_transaction("buy"), WALLET, signature="amm-buy"
    )

    assert summary is not None
    assert summary["side"] == "buy"
    assert summary["sol_amount"] == pytest.approx(5.867620561)
    assert summary["gross_sol"] == pytest.approx(5.894692482)
    assert summary["fee_sol"] == pytest.approx(0.027071921)
    assert summary["net_sol"] == pytest.approx(5.867620561)


def test_amm_wsol_sell_uses_pool_vault_flow():
    summary = get_trade_summary(
        build_transaction("sell"), WALLET, signature="amm-sell"
    )

    assert summary is not None
    assert summary["side"] == "sell"
    assert summary["sol_amount"] == pytest.approx(4.948906527)
    assert summary["gross_sol"] == pytest.approx(4.948906527)
    assert summary["fee_sol"] == pytest.approx(0.023194492)
    assert summary["net_sol"] == pytest.approx(4.925712035)
