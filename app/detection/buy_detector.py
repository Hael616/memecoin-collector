from app.config import PUMP_PROGRAM_ID
from app.detection.sol_parser import get_pumpfun_trade

BUY_INSTRUCTIONS = {
    "Buy",
    "BuyV2",
    "BuyExactQuoteInV2",
}


SELL_INSTRUCTIONS = {
    "Sell",
    "SellV2",
}


def detect_pumpfun_trade(
    transaction: dict, wallet_address: str | None = None
) -> dict | None:
    if wallet_address:
        return get_pumpfun_trade(transaction, wallet_address)

    meta = transaction.get("meta")

    if not meta:
        return None

    logs = meta.get("logMessages") or []

    pumpfun_detected = False
    trade_type = None

    for log in logs:
        if PUMP_PROGRAM_ID in log:
            pumpfun_detected = True

        if "Instruction: BuyExactQuoteInV2" in log:
            trade_type = "buy"
        elif "Instruction: BuyV2" in log:
            trade_type = "buy"
        elif "Instruction: Buy" in log:
            trade_type = "buy"
        elif "Instruction: SellV2" in log:
            trade_type = "sell"
        elif "Instruction: Sell" in log:
            trade_type = "sell"

    if not pumpfun_detected or not trade_type:
        return None

    return {
        "type": trade_type,
        "transaction": transaction,
    }


def analyze_pumpfun_trade(transaction: dict, wallet_address: str) -> dict | None:
    return get_pumpfun_trade(transaction, wallet_address)
