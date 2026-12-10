from __future__ import annotations

from decimal import Decimal
from typing import Any

from app.config import PUMP_AMM_PROGRAM_ID, WSOL_MINT
from app.detection.base58 import base58_encode

# Anchor discriminator for the PumpSwap `Pool` account.
POOL_DISCRIMINATOR = bytes([241, 154, 109, 4, 17, 177, 109, 188])

# Borsh layout offsets (after the 8-byte discriminator).
_BASE_MINT_OFFSET = 43
_QUOTE_MINT_OFFSET = 75
_BASE_VAULT_OFFSET = 139
_QUOTE_VAULT_OFFSET = 171
_MIN_POOL_SIZE = _QUOTE_VAULT_OFFSET + 32

LAMPORTS_PER_SOL = Decimal("1000000000")


def decode_amm_pool(data: bytes) -> dict[str, str] | None:
    """Decode the addresses needed to price a PumpSwap pool.

    Only the stable prefix of the account is read: base/quote mints and the
    two pool vaults. Newer layouts append fields after `coin_creator`, so the
    account can be longer than the IDL's original 287 bytes.
    """
    if len(data) < _MIN_POOL_SIZE or data[:8] != POOL_DISCRIMINATOR:
        return None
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


def find_amm_pool_accounts(
    transaction: dict, token_mint: str
) -> dict[str, str] | None:
    """Locate the PumpSwap pool and vaults used to trade `token_mint`.

    The first nine accounts are identical across every buy/sell instruction:
    pool, user, global_config, base_mint, quote_mint, user base/quote ATAs,
    then the two pool vaults.
    """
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
            "pool": accounts[0],
            "base_mint": accounts[3],
            "quote_mint": accounts[4],
            "base_vault": accounts[7],
            "quote_vault": accounts[8],
        }
    return None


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

    Only WSOL-quoted pools have a SOL price. Token/token pools still trade, but
    their reserves cannot be converted to SOL without an extra quote price.
    """
    if pool_accounts.get("quote_mint") != WSOL_MINT:
        return None

    amounts = _post_token_amounts(transaction)
    base_entry = amounts.get(pool_accounts["base_vault"])
    quote_entry = amounts.get(pool_accounts["quote_vault"])
    if base_entry is None or quote_entry is None:
        return None

    base_raw, base_decimals = base_entry
    quote_raw, quote_decimals = quote_entry
    if base_raw <= 0 or quote_decimals != 9:
        return None

    base_reserves = Decimal(base_raw) / (Decimal(10) ** base_decimals)
    quote_reserves = Decimal(quote_raw) / LAMPORTS_PER_SOL
    if base_reserves <= 0:
        return None

    price_sol = quote_reserves / base_reserves
    return {
        "price_sol": price_sol,
        "liquidity_sol": quote_reserves * 2,
        "base_reserves": base_reserves,
        "quote_reserves": quote_reserves,
        "amm_pool": pool_accounts["pool"],
    }
