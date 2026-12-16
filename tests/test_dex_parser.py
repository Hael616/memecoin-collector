import base64
from decimal import Decimal

import pytest

from app.analytics.wallet_stats import summarize_trades
from app.config import (
    METEORA_DLMM_PROGRAM_ID,
    ORCA_WHIRLPOOL_PROGRAM_ID,
    RAYDIUM_AMM_PROGRAM_ID,
    RAYDIUM_CLMM_PROGRAM_ID,
    RAYDIUM_CPMM_PROGRAM_ID,
    WSOL_MINT,
)
from app.detection.base58 import base58_encode
from app.detection.dex_parser import get_dex_trade
from app.detection.sol_parser import get_trade_summary
from app.models.trade import Trade

WALLET = "dex-wallet-a"
MINT = "dex-mint-a"
OTHER_MINT = "dex-mint-b"
TOKEN_DECIMALS = 6
FEE_LAMPORTS = 15_030


def build_transaction(
    *,
    wallet_tokens: dict[str, tuple[int, int, int]] | None = None,
    wsol_pre: int = 0,
    wsol_post: int = 0,
    native_delta_lamports: int = -1_500_015_030,
    fee_lamports: int = FEE_LAMPORTS,
    program_id: str = RAYDIUM_CLMM_PROGRAM_ID,
    logs: list[str] | None = None,
    instructions: list[dict] | None = None,
    err: object = None,
) -> dict:
    if wallet_tokens is None:
        wallet_tokens = {MINT: (0, 2_000_000_000, TOKEN_DECIMALS)}
    account_keys = [
        WALLET,
        "dex-pool",
        "wallet-token-account",
        "wallet-wsol-account",
    ]
    pre_token_balances = []
    post_token_balances = []
    for index, (mint, (pre, post, decimals)) in enumerate(
        wallet_tokens.items(), start=2
    ):
        if pre:
            pre_token_balances.append(
                {
                    "owner": WALLET,
                    "mint": mint,
                    "accountIndex": index,
                    "uiTokenAmount": {
                        "amount": str(pre),
                        "decimals": decimals,
                    },
                }
            )
        if post:
            post_token_balances.append(
                {
                    "owner": WALLET,
                    "mint": mint,
                    "accountIndex": index,
                    "uiTokenAmount": {
                        "amount": str(post),
                        "decimals": decimals,
                    },
                }
            )
    wsol_index = len(wallet_tokens) + 2
    if wsol_pre:
        pre_token_balances.append(
            {
                "owner": WALLET,
                "mint": WSOL_MINT,
                "accountIndex": wsol_index,
                "uiTokenAmount": {"amount": str(wsol_pre), "decimals": 9},
            }
        )
    if wsol_post:
        post_token_balances.append(
            {
                "owner": WALLET,
                "mint": WSOL_MINT,
                "accountIndex": wsol_index,
                "uiTokenAmount": {"amount": str(wsol_post), "decimals": 9},
            }
        )

    if logs is None:
        logs = [
            f"Program {program_id} invoke [1]",
            "Program log: Instruction: Swap",
            f"Program {program_id} success",
        ]
    if instructions is None:
        instructions = [{"programId": program_id}]

    return {
        "slot": 123,
        "blockTime": 1_710_000_000,
        "meta": {
            "err": err,
            "fee": fee_lamports,
            "logMessages": logs,
            "preBalances": [10_000_000_000, 0, 0, 0],
            "postBalances": [10_000_000_000 + native_delta_lamports, 0, 0, 0],
            "preTokenBalances": pre_token_balances,
            "postTokenBalances": post_token_balances,
        },
        "message": {
            "accountKeys": account_keys,
            "instructions": instructions,
        },
    }


def test_direct_dex_buy_from_native_sol_settlement():
    transaction = build_transaction(
        native_delta_lamports=-(1_500_000_000 + FEE_LAMPORTS)
    )

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "buy"
    assert trade["mint"] == MINT
    assert trade["sol_amount"] == Decimal("1.5")
    assert trade["token_amount"] == Decimal("2000")
    assert trade["token_decimals"] == TOKEN_DECIMALS
    assert trade["tx_fee_sol"] == Decimal("0.00001503")
    assert trade["program"] == "raydium_clmm"


def test_direct_dex_sell_received_into_wrapped_sol_account():
    transaction = build_transaction(
        wallet_tokens={MINT: (2_000_000_000, 0, TOKEN_DECIMALS)},
        wsol_post=3_000_000_000,
        native_delta_lamports=-FEE_LAMPORTS,
    )

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "sell"
    assert trade["sol_amount"] == Decimal("3")
    assert trade["token_amount"] == Decimal("-2000")
    assert trade["tx_fee_sol"] == Decimal("0.00001503")


def test_direct_dex_sell_unwrapped_into_native_sol():
    transaction = build_transaction(
        wallet_tokens={MINT: (2_000_000_000, 0, TOKEN_DECIMALS)},
        native_delta_lamports=3_000_000_000 - FEE_LAMPORTS,
    )

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "sell"
    assert trade["sol_amount"] == Decimal("3")
    assert trade["token_amount"] == Decimal("-2000")


def test_direct_dex_buy_spends_existing_wsol_and_native_fee():
    transaction = build_transaction(
        wsol_pre=1_000_000_000,
        wsol_post=250_000_000,
        native_delta_lamports=-FEE_LAMPORTS,
    )

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "buy"
    assert trade["sol_amount"] == Decimal("0.75")


def test_direct_dex_summary_matches_trade_contract():
    transaction = build_transaction(
        native_delta_lamports=-(1_500_000_000 + FEE_LAMPORTS)
    )

    summary = get_trade_summary(
        transaction, WALLET, signature="dex-buy-sig"
    )

    assert summary is not None
    assert summary["signature"] == "dex-buy-sig"
    assert summary["timestamp"] == 1_710_000_000
    assert summary["wallet"] == WALLET
    assert summary["side"] == "buy"
    assert summary["mint"] == MINT
    assert summary["sol_amount"] == 1.5
    assert summary["gross_sol"] == 1.5
    assert summary["fee_sol"] == 0.0
    assert summary["net_sol"] == 1.5
    assert summary["tx_fee_sol"] == pytest.approx(0.00001503)
    assert summary["token_amount"] == 2000.0
    assert summary["token_decimals"] == TOKEN_DECIMALS
    assert summary["program"] == "raydium_clmm"
    assert summary["post_trade_state"] is None
    assert summary["pool_address"] is None


def test_direct_dex_buy_reconstructs_ownerless_wallet_token_account():
    transaction = build_transaction(
        native_delta_lamports=-(1_500_000_000 + FEE_LAMPORTS)
    )
    for entry in (
        transaction["meta"]["preTokenBalances"]
        + transaction["meta"]["postTokenBalances"]
    ):
        entry.pop("owner", None)
    transaction["message"]["instructions"] = [
        {
            "programId": "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL",
            "parsed": {
                "type": "createIdempotent",
                "info": {
                    "account": "wallet-token-account",
                    "mint": MINT,
                    "wallet": WALLET,
                },
            },
        }
    ]

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "buy"
    assert trade["mint"] == MINT
    assert trade["token_amount"] == Decimal("2000")


def test_direct_dex_sell_reconstructs_ownerless_source_from_authority():
    transaction = build_transaction(
        wallet_tokens={MINT: (2_000_000_000, 0, TOKEN_DECIMALS)},
        native_delta_lamports=3_000_000_000 - FEE_LAMPORTS,
    )
    for entry in (
        transaction["meta"]["preTokenBalances"]
        + transaction["meta"]["postTokenBalances"]
    ):
        entry.pop("owner", None)
    transaction["message"]["instructions"] = [
        {
            "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
            "parsed": {
                "type": "transferChecked",
                "info": {
                    "source": "wallet-token-account",
                    "destination": "dex-pool",
                    "authority": WALLET,
                    "mint": MINT,
                    "tokenAmount": {
                        "amount": "2000000000",
                        "decimals": TOKEN_DECIMALS,
                    },
                },
            },
        }
    ]

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "sell"
    assert trade["token_amount"] == Decimal("-2000")


@pytest.mark.parametrize(
    ("program_id", "name"),
    [
        (RAYDIUM_AMM_PROGRAM_ID, "raydium_amm"),
        (RAYDIUM_CPMM_PROGRAM_ID, "raydium_cpmm"),
        (RAYDIUM_CLMM_PROGRAM_ID, "raydium_clmm"),
        (METEORA_DLMM_PROGRAM_ID, "meteora_dlmm"),
        (ORCA_WHIRLPOOL_PROGRAM_ID, "orca_whirlpool"),
    ],
)
def test_all_supported_direct_dex_programs_are_classified(program_id, name):
    transaction = build_transaction(program_id=program_id)

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["program"] == name


@pytest.mark.parametrize("encoding", ["base58", "base64", "hex"])
def test_raydium_amm_swap_tag_is_detected_without_instruction_log(encoding):
    payload = bytes([9]) + b"\x00" * 15
    if encoding == "base58":
        data = base58_encode(payload)
    elif encoding == "base64":
        data = base64.b64encode(payload).decode("ascii")
    else:
        data = payload.hex()
    transaction = build_transaction(
        logs=[
            f"Program {RAYDIUM_AMM_PROGRAM_ID} invoke [1]",
            "Program log: ray_log: crypto",
            f"Program {RAYDIUM_AMM_PROGRAM_ID} success",
        ],
        instructions=[
            {"programId": RAYDIUM_AMM_PROGRAM_ID, "data": data}
        ],
    )

    trade = get_dex_trade(transaction, WALLET)

    assert trade is not None
    assert trade["side"] == "buy"
    assert trade["program"] == "raydium_amm"


def test_raydium_amm_non_swap_instruction_is_not_a_trade():
    transaction = build_transaction(
        logs=[
            f"Program {RAYDIUM_AMM_PROGRAM_ID} invoke [1]",
            f"Program {RAYDIUM_AMM_PROGRAM_ID} success",
        ],
        instructions=[
            {
                "programId": RAYDIUM_AMM_PROGRAM_ID,
                "data": base58_encode(bytes([1]) + b"\x00" * 15),
            }
        ],
    )

    assert get_dex_trade(transaction, WALLET) is None


def test_token_to_token_swap_is_skipped():
    transaction = build_transaction(
        wallet_tokens={
            MINT: (0, 2_000_000_000, TOKEN_DECIMALS),
            OTHER_MINT: (1_000_000_000, 0, TOKEN_DECIMALS),
        },
        native_delta_lamports=-FEE_LAMPORTS,
    )

    assert get_dex_trade(transaction, WALLET) is None


def test_liquidity_instruction_is_not_classified_as_swap():
    transaction = build_transaction(
        logs=[
            f"Program {RAYDIUM_CLMM_PROGRAM_ID} invoke [1]",
            "Program log: Instruction: AddLiquidity",
            f"Program {RAYDIUM_CLMM_PROGRAM_ID} success",
        ]
    )

    assert get_dex_trade(transaction, WALLET) is None


def test_zero_sol_settlement_is_skipped():
    transaction = build_transaction(
        native_delta_lamports=0, fee_lamports=0
    )

    assert get_dex_trade(transaction, WALLET) is None


def test_failed_direct_dex_transaction_is_skipped():
    transaction = build_transaction(
        err={"InstructionError": [0, {"Custom": 1}]}
    )

    assert get_dex_trade(transaction, WALLET) is None


def test_non_dex_invocation_and_other_wallet_are_ignored():
    transaction = build_transaction()

    assert get_dex_trade(transaction, "unrelated-wallet") is None
    plugins = build_transaction(
        program_id="not-a-dex-program",
        logs=["Program not-a-dex-program invoke [1]"],
    )
    assert get_dex_trade(plugins, WALLET) is None


def test_direct_dex_round_trip_uses_gross_buy_and_net_sell_accounting():
    buy = get_trade_summary(
        build_transaction(
            native_delta_lamports=-(1_500_000_000 + FEE_LAMPORTS)
        ),
        WALLET,
        signature="dex-buy",
        timestamp=1_710_000_100,
    )
    sell = get_trade_summary(
        build_transaction(
            wallet_tokens={MINT: (2_000_000_000, 0, TOKEN_DECIMALS)},
            native_delta_lamports=3_000_000_000 - FEE_LAMPORTS,
        ),
        WALLET,
        signature="dex-sell",
        timestamp=1_710_000_200,
    )

    assert buy is not None and sell is not None
    performance = summarize_trades(
        [
            Trade.from_summary(buy),
            Trade.from_summary(sell),
        ]
    )

    assert performance.cost_basis_sol == pytest.approx(Decimal("1.50001503"))
    assert performance.proceeds_sol == pytest.approx(Decimal("2.99998497"))
    assert performance.realized_pnl_sol == pytest.approx(Decimal("1.49996994"))
    assert performance.tx_fee_sol == pytest.approx(Decimal("0.00003006"))
