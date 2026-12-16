import base64
from decimal import Decimal

from app.config import PUMP_AMM_PROGRAM_ID, PUMP_PROGRAM_ID, WSOL_MINT
from app.detection.amm_parser import (
    amm_post_trade_state,
    amm_quote_transfers,
    amm_quote_vault_delta,
    amm_spendable_quote_in,
    find_amm_pool_accounts,
)
from app.detection.dex_parser import get_dex_trade
from app.detection.pump_event import (
    PumpTradeEvent,
    parse_trade_events,
    trade_event_state,
)
from app.detection.token_accounts import wallet_token_deltas

LAMPORTS_PER_SOL = 1_000_000_000
PUMP_PROGRAM_IDS = {PUMP_PROGRAM_ID, PUMP_AMM_PROGRAM_ID}
PARSER_VERSION = "3"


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


def _get_account_pre_balances(transaction: dict) -> dict[str, int]:
    message = transaction.get("message") or {}
    if not message:
        message = (transaction.get("transaction") or {}).get("message") or {}

    account_keys = message.get("accountKeys") or []
    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preBalances") or []

    balances: dict[str, int] = {}
    for index, account_key in enumerate(account_keys):
        public_key = (
            account_key.get("pubkey") if isinstance(account_key, dict) else account_key
        )
        if public_key and index < len(pre_balances):
            balances[public_key] = pre_balances[index]
    return balances


def _get_account_balance_deltas(transaction: dict) -> dict[str, int]:
    message = transaction.get("message") or {}
    if not message:
        message = (transaction.get("transaction") or {}).get("message") or {}

    account_keys = message.get("accountKeys") or []
    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preBalances") or []
    post_balances = meta.get("postBalances") or []

    deltas: dict[str, int] = {}
    for index, account_key in enumerate(account_keys):
        public_key = (
            account_key.get("pubkey") if isinstance(account_key, dict) else account_key
        )
        if (
            public_key
            and index < len(pre_balances)
            and index < len(post_balances)
        ):
            deltas[public_key] = post_balances[index] - pre_balances[index]
    return deltas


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

    deltas = wallet_token_deltas(transaction, wallet_address)
    candidates = {
        mint
        for mint, (delta, _decimals) in deltas.items()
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


def _select_trade_event(
    transaction: dict,
    wallet_address: str,
    direction: str,
    token_mint: str,
) -> PumpTradeEvent | None:
    meta = transaction.get("meta") or {}
    expected_is_buy = direction == "buy"
    for event in parse_trade_events(meta.get("logMessages") or []):
        if (
            event.mint == token_mint
            and event.user == wallet_address
            and event.is_buy == expected_is_buy
        ):
            return event
    return None


def _amm_wsol_quote_values(
    transaction: dict, pool: dict[str, str], direction: str
) -> tuple[int, int, int, int] | None:
    """Return (quote, gross, fee, net) in lamports for a WSOL PumpSwap leg.

    Jupiter routes often move wrapped SOL through temporary token accounts, so
    the wallet's native SOL delta is only rent. The pool's quote vault is the
    authoritative source for the swap size.
    """
    delta = amm_quote_vault_delta(transaction, pool["quote_vault"])
    if delta is None:
        return None
    raw_delta, decimals = delta
    if decimals != 9:
        return None

    if direction == "buy" and raw_delta > 0:
        net = raw_delta
        gross = amm_spendable_quote_in(transaction, pool["base_mint"])
        if gross is None or gross < net:
            gross = net
        return net, gross, gross - net, net

    if direction == "sell" and raw_delta < 0:
        gross = -raw_delta
        transfers = amm_quote_transfers(transaction, pool["quote_vault"])
        net = min(max(transfers, default=gross), gross)
        return gross, gross, gross - net, net

    return None


def get_pumpfun_trade(transaction: dict, wallet_address: str) -> dict | None:
    meta = transaction.get("meta") or {}
    log_messages = meta.get("logMessages") or []

    direction = _get_trade_direction(log_messages)
    if direction is None:
        return None

    token_mint = _get_token_mint(transaction, wallet_address, direction)
    if token_mint is None:
        return None

    trade_event = _select_trade_event(
        transaction, wallet_address, direction, token_mint
    )

    amm_quote_values = None
    if trade_event is None and _is_amm_trade(log_messages):
        pool = find_amm_pool_accounts(transaction, token_mint)
        if pool is not None and pool["quote_mint"] == WSOL_MINT:
            amm_quote_values = _amm_wsol_quote_values(
                transaction, pool, direction
            )

    all_movements = _get_wallet_transfer_movements(transaction, wallet_address)
    if (
        direction == "buy"
        and not all_movements
        and trade_event is None
        and amm_quote_values is None
    ):
        return None

    relevant_movements = _get_wallet_transfer_movements(
        transaction,
        wallet_address,
        direction="outgoing" if direction == "buy" else "incoming",
    )
    wallet_balance_delta = _get_wallet_balance_delta(transaction, wallet_address)
    if (
        direction == "sell"
        and not relevant_movements
        and wallet_balance_delta <= 0
        and trade_event is None
        and amm_quote_values is None
    ):
        return None

    tx_fee_lamports = int(meta.get("fee") or 0)
    if trade_event is not None:
        quote_lamports = trade_event.sol_amount
        fee_lamports = trade_event.fee + trade_event.creator_fee
        if direction == "buy":
            net_lamports = quote_lamports
            gross_lamports = net_lamports + fee_lamports
        else:
            gross_lamports = quote_lamports
            net_lamports = max(gross_lamports - fee_lamports, 0)
    elif amm_quote_values is not None:
        (
            quote_lamports,
            gross_lamports,
            fee_lamports,
            net_lamports,
        ) = amm_quote_values
    else:
        instruction_quote_lamports = None
        _, instruction_data = _get_pumpfun_instruction_data(transaction)
        if len(instruction_data) >= 16:
            try:
                instruction_quote_lamports = decode_u64_at_offset(
                    instruction_data, 8
                )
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
            quote_lamports = wallet_balance_delta + tx_fee_lamports

        if quote_lamports is None:
            return None

        net_lamports = quote_lamports
        if direction == "buy":
            pre_balances = _get_account_pre_balances(transaction)
            fee_lamports = sum(
                movement["lamports"]
                for movement in all_movements
                if movement["lamports"] != quote_lamports
                and pre_balances.get(movement["destination"], 0) > 0
            )
            gross_lamports = net_lamports + fee_lamports
        else:
            deltas = _get_account_balance_deltas(transaction)
            outflows = [
                -delta
                for public_key, delta in deltas.items()
                if public_key != wallet_address and delta < 0
            ]
            curve_outflow = max(outflows, default=0)
            gross_lamports = max(net_lamports, curve_outflow)
            fee_lamports = gross_lamports - net_lamports

    matching = [
        movement
        for movement in relevant_movements
        if movement["lamports"] == quote_lamports
    ]
    if not matching:
        matching = [
            {
                "source": wallet_address if direction == "buy" else None,
                "destination": wallet_address if direction == "sell" else None,
                "lamports": quote_lamports,
                "sol": str(lamports_to_sol(quote_lamports)),
            }
        ]

    quote_movement = matching[0]
    other_movements = [
        movement for movement in all_movements if movement != quote_movement
    ]

    return {
        "direction": direction,
        "program_id": (
            PUMP_AMM_PROGRAM_ID if _is_amm_trade(log_messages) else PUMP_PROGRAM_ID
        ),
        "token_mint": token_mint,
        "quote_lamports": quote_lamports,
        "quote_sol": str(lamports_to_sol(quote_lamports)),
        "gross_lamports": gross_lamports,
        "gross_sol": str(lamports_to_sol(gross_lamports)),
        "fee_lamports": fee_lamports,
        "fee_sol": str(lamports_to_sol(fee_lamports)),
        "net_lamports": net_lamports,
        "net_sol": str(lamports_to_sol(net_lamports)),
        "tx_fee_lamports": tx_fee_lamports,
        "tx_fee_sol": str(lamports_to_sol(tx_fee_lamports)),
        "quote_movement": quote_movement,
        "all_wallet_sol_movements": all_movements,
        "other_sol_movements": other_movements,
        "trade_event": trade_event,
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
        dex_trade = get_dex_trade(transaction, wallet_address)
        if dex_trade is None:
            return None
        return {
            "signature": signature or transaction.get("signature") or "",
            "timestamp": (
                timestamp if timestamp is not None else transaction.get("blockTime")
            ),
            "wallet": wallet_address,
            "side": dex_trade["side"],
            "mint": dex_trade["mint"],
            "sol_amount": float(dex_trade["sol_amount"]),
            "gross_sol": float(dex_trade["sol_amount"]),
            # Direct-DEX protocol fees are embedded in the observed SOL
            # settlement, so no separate fee component is fabricated.
            "fee_sol": 0.0,
            "net_sol": float(dex_trade["sol_amount"]),
            "tx_fee_sol": float(dex_trade["tx_fee_sol"]),
            "token_amount": float(dex_trade["token_amount"]),
            "token_decimals": dex_trade["token_decimals"],
            "program": dex_trade["program"],
            "post_trade_state": None,
            "pool_address": None,
        }

    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preTokenBalances") or []
    post_balances = meta.get("postTokenBalances") or []
    balance_items = [
        item
        for item in post_balances + pre_balances
        if item.get("mint") == trade["token_mint"]
    ]
    delta_decimals = None
    wallet_deltas = wallet_token_deltas(transaction, wallet_address)
    if trade["token_mint"] in wallet_deltas:
        raw_delta, delta_decimals = wallet_deltas[trade["token_mint"]]
    else:
        deltas = _get_token_balance_deltas(
            pre_balances, post_balances, wallet_address, owned_only=True
        )
        if trade["token_mint"] not in deltas:
            deltas = _get_token_balance_deltas(
                pre_balances, post_balances, wallet_address, owned_only=False
            )
        raw_delta = deltas.get(trade["token_mint"], 0)
    if balance_items:
        decimals = int(
            (balance_items[0].get("uiTokenAmount") or {}).get("decimals", 0)
        )
    elif delta_decimals is not None:
        decimals = delta_decimals
    else:
        decimals = 0
    delta = Decimal(raw_delta) / (Decimal(10) ** Decimal(decimals))

    event = trade.get("trade_event")
    post_trade_state = (
        trade_event_state(event, decimals) if event is not None else None
    )

    pool_address = None
    if (
        post_trade_state is None
        and trade["program_id"] == PUMP_AMM_PROGRAM_ID
    ):
        pool_accounts = find_amm_pool_accounts(
            transaction, trade["token_mint"]
        )
        if pool_accounts is not None:
            pool_address = pool_accounts["pool"]
            post_trade_state = amm_post_trade_state(
                transaction, pool_accounts
            )

    return {
        "signature": signature or transaction.get("signature") or "",
        "timestamp": (
            timestamp if timestamp is not None else transaction.get("blockTime")
        ),
        "wallet": wallet_address,
        "side": trade["direction"],
        "mint": trade["token_mint"],
        "sol_amount": float(trade["quote_sol"]),
        "gross_sol": float(trade["gross_sol"]),
        "fee_sol": float(trade["fee_sol"]),
        "net_sol": float(trade["net_sol"]),
        "tx_fee_sol": float(trade["tx_fee_sol"]),
        "token_amount": float(delta),
        "token_decimals": decimals,
        "program": (
            "pump_amm"
            if trade["program_id"] == PUMP_AMM_PROGRAM_ID
            else "pump.fun"
        ),
        "post_trade_state": post_trade_state,
        "pool_address": pool_address,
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
