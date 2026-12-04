import base64
from decimal import Decimal

from app.config import PUMP_AMM_PROGRAM_ID, PUMP_PROGRAM_ID

LAMPORTS_PER_SOL = 1_000_000_000
WSOL_MINT = "So11111111111111111111111111111111111111112"
PUMP_PROGRAM_IDS = {PUMP_PROGRAM_ID, PUMP_AMM_PROGRAM_ID}


def lamports_to_sol(lamports: int) -> Decimal:
    return Decimal(lamports) / Decimal(LAMPORTS_PER_SOL)


def decode_u64_at_offset(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 8 > len(data):
        raise ValueError(
            f"Need 8 bytes available at offset {offset} in {len(data)} byte payload"
        )

    return int.from_bytes(data[offset : offset + 8], byteorder="little", signed=False)


def _decode_instruction_data(data: str | bytes | None) -> bytes:
    if data is None:
        return b""

    if isinstance(data, bytes):
        return data

    if isinstance(data, str):
        try:
            return base64.b64decode(data, validate=True)
        except Exception:
            pass

        try:
            return bytes.fromhex(data)
        except ValueError:
            pass

        alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
        try:
            value = 0
            for character in data:
                value = value * 58 + alphabet.index(character)
            decoded = value.to_bytes((value.bit_length() + 7) // 8, "big")
            return b"\x00" * (len(data) - len(data.lstrip("1"))) + decoded
        except (ValueError, OverflowError):
            return b""

    return b""


def _normalize_transfer(movement: dict) -> dict:
    lamports = movement.get("lamports")
    if not isinstance(lamports, int):
        return None

    return {
        "source": movement.get("source"),
        "destination": movement.get("destination"),
        "lamports": lamports,
        "sol": str(lamports_to_sol(lamports)),
    }


def _get_wallet_transfer_movements(
    transaction: dict, wallet_address: str, *, direction: str | None = None
) -> list[dict]:
    meta = transaction.get("meta") or {}
    inner_instructions = meta.get("innerInstructions") or []
    movements: list[dict] = []

    for inner in inner_instructions:
        for instruction in inner.get("instructions", []):
            parsed = instruction.get("parsed")
            if not parsed or parsed.get("type") not in {"transfer", "transferChecked"}:
                continue

            info = parsed.get("info") or {}
            source = info.get("source")
            destination = info.get("destination")
            lamports = info.get("lamports")
            if parsed.get("type") == "transferChecked":
                if info.get("mint") != WSOL_MINT:
                    continue
                amount = (info.get("tokenAmount") or {}).get("amount")
                try:
                    lamports = int(amount)
                except (TypeError, ValueError):
                    continue

            if not isinstance(lamports, int):
                continue

            if source == wallet_address or info.get("authority") == wallet_address:
                relevant = "outgoing"
            elif destination == wallet_address:
                relevant = "incoming"
            else:
                continue

            if direction and relevant != direction:
                continue

            normalized = _normalize_transfer(
                {
                    "source": source,
                    "destination": destination,
                    "lamports": lamports,
                }
            )
            if normalized is not None:
                movements.append(normalized)

    return movements


def _get_wallet_balance_delta(transaction: dict, wallet_address: str) -> int:
    message = transaction.get("message") or {}
    if not message:
        message = (transaction.get("transaction") or {}).get("message") or {}

    account_keys = message.get("accountKeys") or []
    wallet_index = None
    for index, account_key in enumerate(account_keys):
        public_key = (
            account_key.get("pubkey") if isinstance(account_key, dict) else account_key
        )
        if public_key == wallet_address:
            wallet_index = index
            break

    if wallet_index is None:
        return 0

    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preBalances") or []
    post_balances = meta.get("postBalances") or []
    if wallet_index >= len(pre_balances) or wallet_index >= len(post_balances):
        return 0

    return post_balances[wallet_index] - pre_balances[wallet_index]


def _get_trade_direction(log_messages: list[str]) -> str | None:
    trade_type = None
    for log in log_messages:
        instruction = log.split("Instruction:", 1)[-1].strip()
        if instruction in {
            "Buy",
            "BuyV2",
            "BuyExactQuoteIn",
            "BuyExactQuoteInV2",
        }:
            trade_type = "buy"
        elif instruction in {"Sell", "SellExactQuoteIn", "SellV2"}:
            trade_type = "sell"
    return trade_type


def _is_amm_trade(log_messages: list[str]) -> bool:
    return any(PUMP_AMM_PROGRAM_ID in log for log in log_messages)


def _get_token_mint(
    transaction: dict, wallet_address: str, direction: str
) -> str | None:
    meta = transaction.get("meta") or {}
    if not meta:
        return None

    pre_balances = meta.get("preTokenBalances") or []
    post_balances = meta.get("postTokenBalances") or []

    if not pre_balances and not post_balances:
        return None

    deltas = _get_token_balance_deltas(
        pre_balances, post_balances, wallet_address, owned_only=True
    )
    candidates = {
        mint
        for mint, delta in deltas.items()
        if mint != WSOL_MINT
        and ((direction == "buy" and delta > 0) or (direction == "sell" and delta < 0))
    }
    if len(candidates) == 1:
        return candidates.pop()

    # Some RPC responses omit token-balance owners. Only use this fallback
    # when the transaction contains one unambiguous non-WSOL token delta.
    deltas = _get_token_balance_deltas(
        pre_balances, post_balances, wallet_address, owned_only=False
    )
    candidates = {
        mint
        for mint, delta in deltas.items()
        if mint != WSOL_MINT
        and ((direction == "buy" and delta > 0) or (direction == "sell" and delta < 0))
    }
    return candidates.pop() if len(candidates) == 1 else None


def _get_token_balance_deltas(
    pre_balances: list[dict],
    post_balances: list[dict],
    wallet_address: str,
    *,
    owned_only: bool,
) -> dict[str, int]:
    pre_by_index = {}
    for item in pre_balances:
        if owned_only and item.get("owner") != wallet_address:
            continue
        mint = item.get("mint")
        if mint:
            pre_by_index[(item.get("accountIndex"), mint)] = int(
                (item.get("uiTokenAmount") or {}).get("amount", 0)
            )

    deltas: dict[str, int] = {}
    for post in post_balances:
        if owned_only and post.get("owner") != wallet_address:
            continue
        mint = post.get("mint")
        if not mint:
            continue
        key = (post.get("accountIndex"), mint)
        post_amount = int((post.get("uiTokenAmount") or {}).get("amount", 0))
        deltas[mint] = deltas.get(mint, 0) + post_amount - pre_by_index.get(key, 0)

    for key, pre_amount in pre_by_index.items():
        mint = key[1]
        if not any(
            post.get("accountIndex") == key[0] and post.get("mint") == mint
            for post in post_balances
        ):
            deltas[mint] = deltas.get(mint, 0) - pre_amount
    return deltas


def _get_pumpfun_instruction_data(transaction: dict) -> tuple[str | None, bytes]:
    message = transaction.get("message") or {}
    if not message:
        message = (transaction.get("transaction") or {}).get("message") or {}
    account_keys = message.get("accountKeys") or []
    instructions = message.get("instructions") or []

    for instruction in instructions:
        if instruction.get("programId") in PUMP_PROGRAM_IDS:
            return instruction.get("data"), _decode_instruction_data(
                instruction.get("data")
            )

        program_id_index = instruction.get("programIdIndex")
        if program_id_index is None or program_id_index >= len(account_keys):
            continue

        program_key = account_keys[program_id_index]
        program_id = (
            program_key.get("pubkey") if isinstance(program_key, dict) else program_key
        )
        if program_id not in PUMP_PROGRAM_IDS:
            continue

        return instruction.get("data"), _decode_instruction_data(
            instruction.get("data")
        )

    return None, b""


def get_pumpfun_trade(transaction: dict, wallet_address: str) -> dict | None:
    meta = transaction.get("meta") or {}
    log_messages = meta.get("logMessages") or []

    direction = _get_trade_direction(log_messages)
    if direction is None:
        return None

    all_movements = _get_wallet_transfer_movements(transaction, wallet_address)
    if direction == "buy" and not all_movements:
        return None

    relevant_movements = _get_wallet_transfer_movements(
        transaction,
        wallet_address,
        direction="outgoing" if direction == "buy" else "incoming",
    )
    wallet_balance_delta = _get_wallet_balance_delta(transaction, wallet_address)
    if direction == "sell" and not relevant_movements and wallet_balance_delta <= 0:
        return None

    instruction_quote_lamports = None
    _, instruction_data = _get_pumpfun_instruction_data(transaction)
    if len(instruction_data) >= 16:
        try:
            instruction_quote_lamports = decode_u64_at_offset(instruction_data, 8)
        except ValueError:
            instruction_quote_lamports = None

    quote_lamports = next(
        (
            movement["lamports"]
            for movement in relevant_movements
            if movement["lamports"] == instruction_quote_lamports
        ),
        None,
    )
    if quote_lamports is None and relevant_movements:
        quote_lamports = (
            sum(movement["lamports"] for movement in relevant_movements)
            if _is_amm_trade(log_messages)
            else max(movement["lamports"] for movement in relevant_movements)
        )
    if quote_lamports is None and direction == "sell":
        fee_lamports = int(meta.get("fee") or 0)
        quote_lamports = wallet_balance_delta + fee_lamports

    if quote_lamports is None:
        return None

    matching = [
        movement
        for movement in relevant_movements
        if movement["lamports"] == quote_lamports
    ]
    if not matching and direction == "sell":
        matching = [
            {
                "source": None,
                "destination": wallet_address,
                "lamports": quote_lamports,
                "sol": str(lamports_to_sol(quote_lamports)),
            }
        ]
    if not matching:
        matching = relevant_movements[:1]

    quote_movement = matching[0]
    other_movements = [
        movement for movement in all_movements if movement != quote_movement
    ]

    token_mint = _get_token_mint(transaction, wallet_address, direction)
    if token_mint is None:
        return None

    return {
        "direction": direction,
        "program_id": (
            PUMP_AMM_PROGRAM_ID if _is_amm_trade(log_messages) else PUMP_PROGRAM_ID
        ),
        "token_mint": token_mint,
        "quote_lamports": quote_lamports,
        "quote_sol": str(lamports_to_sol(quote_lamports)),
        "quote_movement": quote_movement,
        "all_wallet_sol_movements": all_movements,
        "other_sol_movements": other_movements,
    }


def get_trade_summary(
    transaction: dict,
    wallet_address: str,
    *,
    signature: str | None = None,
    timestamp: int | None = None,
) -> dict | None:
    trade = get_pumpfun_trade(transaction, wallet_address)
    if trade is None:
        return None

    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preTokenBalances") or []
    post_balances = meta.get("postTokenBalances") or []
    deltas = _get_token_balance_deltas(
        pre_balances, post_balances, wallet_address, owned_only=True
    )
    if trade["token_mint"] not in deltas:
        deltas = _get_token_balance_deltas(
            pre_balances, post_balances, wallet_address, owned_only=False
        )
    raw_delta = deltas.get(trade["token_mint"], 0)
    balance_items = [
        item
        for item in post_balances + pre_balances
        if item.get("mint") == trade["token_mint"]
    ]
    decimals = (
        int((balance_items[0].get("uiTokenAmount") or {}).get("decimals", 0))
        if balance_items
        else 0
    )
    delta = Decimal(raw_delta) / (Decimal(10) ** Decimal(decimals))

    return {
        "signature": signature or transaction.get("signature") or "",
        "timestamp": (
            timestamp if timestamp is not None else transaction.get("blockTime")
        ),
        "wallet": wallet_address,
        "side": trade["direction"],
        "mint": trade["token_mint"],
        "sol_amount": float(trade["quote_sol"]),
        "token_amount": float(delta),
        "token_decimals": decimals,
        "program": "pump.fun",
    }


def get_sol_movements(transaction: dict, wallet_address: str) -> list[dict]:
    return _get_wallet_transfer_movements(
        transaction, wallet_address, direction="outgoing"
    )


def get_sol_spent(transaction: dict, wallet_address: str) -> dict:
    movements = get_sol_movements(transaction, wallet_address)
    total_lamports = sum(movement["lamports"] for movement in movements)

    return {
        "lamports": total_lamports,
        "sol": lamports_to_sol(total_lamports),
        "movements": movements,
    }
