from __future__ import annotations

import base64
import struct
from decimal import Decimal
from typing import Any

from app.config import PUMP_AMM_PROGRAM_ID, WSOL_MINT
from app.detection.base58 import base58_decode, base58_encode

# Anchor discriminator for the PumpSwap `Pool` account.
POOL_DISCRIMINATOR = bytes([241, 154, 109, 4, 17, 177, 109, 188])

BUY_EXACT_QUOTE_DISCRIMINATORS = {
    bytes([198, 46, 21, 82, 180, 217, 232, 112]),  # buy_exact_quote_in
    bytes([194, 171, 28, 70, 104, 77, 91, 47]),  # buy_exact_quote_in_v2
}

# Borsh layout offsets (after the 8-byte discriminator).
_BASE_MINT_OFFSET = 43
_QUOTE_MINT_OFFSET = 75
_BASE_VAULT_OFFSET = 139
_QUOTE_VAULT_OFFSET = 171
_VIRTUAL_QUOTE_RESERVES_OFFSET = 245
_MIN_POOL_SIZE = _QUOTE_VAULT_OFFSET + 32


def decode_amm_pool(data: bytes) -> dict[str, Any] | None:
    """Decode the addresses and fee adjustment needed to price a pool.

    Only the stable prefix of the account is read. Newer layouts append fields
    after `coin_creator`, so the account can be longer than the original IDL.
    """
    if len(data) < _MIN_POOL_SIZE or data[:8] != POOL_DISCRIMINATOR:
        return None
    virtual_quote_reserves = 0
    if len(data) >= _VIRTUAL_QUOTE_RESERVES_OFFSET + 16:
        virtual_quote_reserves = struct.unpack_from(
            "<q", data, _VIRTUAL_QUOTE_RESERVES_OFFSET
        )[0]
    return {
        "base_mint": base58_encode(
            data[_BASE_MINT_OFFSET : _BASE_MINT_OFFSET + 32]
        ),
        "quote_mint": base58_encode(
            data[_QUOTE_MINT_OFFSET : _QUOTE_MINT_OFFSET + 32]
        ),
        "base_vault": base58_encode(
            data[_BASE_VAULT_OFFSET : _BASE_VAULT_OFFSET + 32]
        ),
        "quote_vault": base58_encode(
            data[_QUOTE_VAULT_OFFSET : _QUOTE_VAULT_OFFSET + 32]
        ),
        "virtual_quote_reserves": virtual_quote_reserves,
    }


def _account_keys(transaction: dict) -> list[str]:
    message = transaction.get("message") or (
        transaction.get("transaction") or {}
    ).get("message") or {}
    keys: list[str] = []
    for key in message.get("accountKeys") or []:
        keys.append(key.get("pubkey") if isinstance(key, dict) else key)
    loaded = (transaction.get("meta") or {}).get("loadedAddresses") or {}
    keys.extend(loaded.get("writable") or [])
    keys.extend(loaded.get("readonly") or [])
    return keys


def _instruction_program_id(instruction: dict, keys: list[str]) -> str | None:
    program_id = instruction.get("programId")
    if program_id:
        return program_id
    index = instruction.get("programIdIndex")
    if index is not None and 0 <= index < len(keys):
        return keys[index]
    return None


def _iter_instructions(transaction: dict):
    message = transaction.get("message") or (
        transaction.get("transaction") or {}
    ).get("message") or {}
    yield from message.get("instructions") or []
    for block in (transaction.get("meta") or {}).get("innerInstructions") or []:
        yield from block.get("instructions") or []


def _resolve_accounts(
    instruction: dict, keys: list[str]
) -> list[str] | None:
    resolved: list[str] = []
    for account in instruction.get("accounts") or []:
        if isinstance(account, int):
            if not 0 <= account < len(keys):
                return None
            resolved.append(keys[account])
        elif isinstance(account, str):
            resolved.append(account)
        else:
            return None
    return resolved or None


def _decode_instruction_data(data: object) -> bytes:
    if isinstance(data, bytes):
        return data
    if not isinstance(data, str):
        return b""
    try:
        return base64.b64decode(data, validate=True)
    except Exception:
        try:
            return base58_decode(data)
        except ValueError:
            return b""


def find_amm_instruction(
    transaction: dict, token_mint: str
) -> dict[str, Any] | None:
    """Return the PumpSwap instruction and decoded data for a token."""
    keys = _account_keys(transaction)
    for instruction in _iter_instructions(transaction):
        if _instruction_program_id(instruction, keys) != PUMP_AMM_PROGRAM_ID:
            continue
        accounts = _resolve_accounts(instruction, keys)
        if accounts is None or len(accounts) < 9:
            continue
        if accounts[3] != token_mint:
            continue
        return {
            "accounts": accounts,
            "data": _decode_instruction_data(instruction.get("data")),
        }
    return None


def find_amm_pool_accounts(
    transaction: dict, token_mint: str
) -> dict[str, str] | None:
    """Locate the PumpSwap pool and vaults used to trade `token_mint`.

    The first nine accounts are identical across every buy/sell instruction:
    pool, user, global_config, base_mint, quote_mint, user base/quote ATAs,
    then the two pool vaults.
    """
    found = find_amm_instruction(transaction, token_mint)
    if found is None:
        return None
    accounts = found["accounts"]
    return {
        "pool": accounts[0],
        "base_mint": accounts[3],
        "quote_mint": accounts[4],
        "base_vault": accounts[7],
        "quote_vault": accounts[8],
    }


def _token_balance_map(
    transaction: dict, label: str
) -> dict[str, tuple[int, int]]:
    keys = _account_keys(transaction)
    meta = transaction.get("meta") or {}
    balances: dict[str, tuple[int, int]] = {}
    for item in meta.get(label) or []:
        index = item.get("accountIndex")
        if index is None or not 0 <= index < len(keys):
            continue
        token_amount = item.get("uiTokenAmount") or {}
        try:
            balances[keys[index]] = (
                int(token_amount.get("amount", 0)),
                int(token_amount.get("decimals", 0)),
            )
        except (TypeError, ValueError):
            continue
    return balances


def amm_quote_vault_delta(
    transaction: dict, quote_vault: str
) -> tuple[int, int] | None:
    """Signed quote-vault change in raw units, with token decimals."""
    pre = _token_balance_map(transaction, "preTokenBalances")
    post = _token_balance_map(transaction, "postTokenBalances")
    if quote_vault not in pre and quote_vault not in post:
        return None
    pre_raw, pre_decimals = pre.get(quote_vault, (0, 0))
    post_raw, post_decimals = post.get(quote_vault, (pre_raw, pre_decimals))
    return post_raw - pre_raw, post_decimals or pre_decimals


def amm_quote_transfers(
    transaction: dict, quote_vault: str, quote_mint: str = WSOL_MINT
) -> list[int]:
    """transferChecked amounts leaving the pool quote vault."""
    transfers: list[int] = []
    for instruction in _iter_instructions(transaction):
        parsed = instruction.get("parsed") or {}
        if parsed.get("type") != "transferChecked":
            continue
        info = parsed.get("info") or {}
        if info.get("mint") != quote_mint:
            continue
        if info.get("source") != quote_vault:
            continue
        try:
            amount = int((info.get("tokenAmount") or {})["amount"])
        except (KeyError, TypeError, ValueError):
            continue
        transfers.append(amount)
    return transfers


def amm_spendable_quote_in(
    transaction: dict, token_mint: str
) -> int | None:
    """Gross quote amount for buy_exact_quote_in / v2, including fees."""
    found = find_amm_instruction(transaction, token_mint)
    if found is None:
        return None
    data = found["data"]
    if len(data) < 16 or data[:8] not in BUY_EXACT_QUOTE_DISCRIMINATORS:
        return None
    return int.from_bytes(data[8:16], "little")


def _post_token_amounts(transaction: dict) -> dict[str, tuple[int, int]]:
    """Map token-account address -> (raw amount, decimals) after the trade."""
    keys = _account_keys(transaction)
    meta = transaction.get("meta") or {}
    amounts: dict[str, tuple[int, int]] = {}
    for item in meta.get("postTokenBalances") or []:
        index = item.get("accountIndex")
        if index is None or not 0 <= index < len(keys):
            continue
        token_amount = item.get("uiTokenAmount") or {}
        try:
            amounts[keys[index]] = (
                int(token_amount.get("amount", 0)),
                int(token_amount.get("decimals", 0)),
            )
        except (TypeError, ValueError):
            continue
    return amounts


def amm_post_trade_state(
    transaction: dict, pool_accounts: dict[str, str]
) -> dict[str, Any] | None:
    """Price a PumpSwap pool from the transaction's own post-trade balances.

    The pool price is always expressed in the pool's quote asset. WSOL-quoted
    pools additionally get a direct SOL price; for other quote assets the
    caller converts with a quote/SOL rate.
    """
    amounts = _post_token_amounts(transaction)
    base_entry = amounts.get(pool_accounts["base_vault"])
    quote_entry = amounts.get(pool_accounts["quote_vault"])
    if base_entry is None or quote_entry is None:
        return None

    base_raw, base_decimals = base_entry
    quote_raw, quote_decimals = quote_entry
    if base_raw <= 0:
        return None

    base_reserves = Decimal(base_raw) / (Decimal(10) ** base_decimals)
    quote_reserves = Decimal(quote_raw) / (Decimal(10) ** quote_decimals)
    if base_reserves <= 0 or quote_reserves <= 0:
        return None

    price_quote = quote_reserves / base_reserves
    state: dict[str, Any] = {
        "price_quote": price_quote,
        "quote_mint": pool_accounts["quote_mint"],
        "base_reserves": base_reserves,
        "quote_reserves": quote_reserves,
        "liquidity_quote": quote_reserves * 2,
        "amm_pool": pool_accounts["pool"],
    }
    if pool_accounts["quote_mint"] == WSOL_MINT:
        state["price_sol"] = price_quote
        state["liquidity_sol"] = quote_reserves * 2
    return state


def apply_virtual_quote_reserves(
    state: dict[str, Any], virtual_quote_reserves: Decimal | None
) -> dict[str, Any]:
    """Apply PumpSwap's signed fee adjustment to quote reserves.

    Effective quote reserves are `quote_vault + virtual_quote_reserves`. The
    adjustment can be negative (fees waiting to be swept).
    """
    if (
        virtual_quote_reserves is None
        or state.get("quote_reserves") is None
        or state.get("base_reserves") is None
    ):
        return state
    base_reserves = state["base_reserves"]
    effective = state["quote_reserves"] + virtual_quote_reserves
    if base_reserves <= 0 or effective <= 0:
        converted = dict(state)
        converted["price_quote"] = None
        return converted

    converted = dict(state)
    converted["virtual_quote_reserves_ui"] = virtual_quote_reserves
    converted["effective_quote_reserves"] = effective
    converted["price_quote"] = effective / base_reserves
    converted["liquidity_quote"] = effective * 2
    if state.get("quote_mint") == WSOL_MINT:
        converted["price_sol"] = converted["price_quote"]
        converted["liquidity_sol"] = effective * 2
    return converted


def apply_quote_price_sol(
    state: dict[str, Any], quote_price_sol: Decimal | None
) -> dict[str, Any]:
    """Convert a quote-denominated pool state into SOL terms."""
    if quote_price_sol is None:
        return state
    price_quote = state.get("price_quote")
    if price_quote is None:
        return state

    converted = dict(state)
    price_sol = price_quote * quote_price_sol
    converted["price_sol"] = price_sol
    quote_reserves = state.get(
        "effective_quote_reserves", state.get("quote_reserves")
    )
    if quote_reserves is not None:
        converted["liquidity_sol"] = quote_reserves * 2 * quote_price_sol
    supply = state.get("token_total_supply_ui")
    if supply is not None:
        converted["market_cap_sol"] = supply * price_sol
    return converted
