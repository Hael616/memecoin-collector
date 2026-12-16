"""Direct-DEX trade detection from wallet balance changes.

Pump.fun and PumpSwap have protocol events/instructions that expose exact quote
amounts. For direct swaps on Raydium, Meteora, and Orca, the wallet's SOL
settlement and traded token balance deltas are the available on-chain evidence.
This module identifies a single-token SOL swap and derives its side and amounts
from those deltas, rejecting ambiguous token-to-token and liquidity operations.
"""

from __future__ import annotations

import base64
from decimal import Decimal
from typing import Any

from app.config import (
    METEORA_DLMM_PROGRAM_ID,
    ORCA_WHIRLPOOL_PROGRAM_ID,
    RAYDIUM_AMM_PROGRAM_ID,
    RAYDIUM_CLMM_PROGRAM_ID,
    RAYDIUM_CPMM_PROGRAM_ID,
    WSOL_MINT,
)
from app.detection.base58 import base58_decode

LAMPORTS_PER_SOL = Decimal("1000000000")

DEX_PROGRAM_ORDER = (
    (RAYDIUM_AMM_PROGRAM_ID, "raydium_amm"),
    (RAYDIUM_CPMM_PROGRAM_ID, "raydium_cpmm"),
    (RAYDIUM_CLMM_PROGRAM_ID, "raydium_clmm"),
    (METEORA_DLMM_PROGRAM_ID, "meteora_dlmm"),
    (ORCA_WHIRLPOOL_PROGRAM_ID, "orca_whirlpool"),
)
DEX_PROGRAMS = dict(DEX_PROGRAM_ORDER)

# Raydium AMM v4 is a non-Anchor program; 9/11 are swapBaseIn/swapBaseOut.
_RAYDIUM_AMM_SWAP_TAGS = {9, 11}


def _lamports_to_sol(lamports: int) -> Decimal:
    return Decimal(lamports) / LAMPORTS_PER_SOL


def _message(transaction: dict[str, Any]) -> dict[str, Any]:
    inner = transaction.get("transaction") or {}
    return transaction.get("message") or inner.get("message") or {}


def _account_keys(transaction: dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for key in _message(transaction).get("accountKeys") or []:
        public_key = key.get("pubkey") if isinstance(key, dict) else key
        if public_key:
            keys.append(str(public_key))
    return keys


def _instruction_program_id(
    instruction: dict[str, Any], keys: list[str]
) -> str | None:
    program_id = instruction.get("programId")
    if program_id:
        return str(program_id)
    index = instruction.get("programIdIndex")
    if isinstance(index, int) and 0 <= index < len(keys):
        return keys[index]
    return None


def _iter_instructions(
    transaction: dict[str, Any],
) -> list[tuple[dict[str, Any], str | None]]:
    keys = _account_keys(transaction)
    message = _message(transaction)
    results: list[tuple[dict[str, Any], str | None]] = []
    for instruction in message.get("instructions") or []:
        if isinstance(instruction, dict):
            results.append(
                (instruction, _instruction_program_id(instruction, keys))
            )
    meta = transaction.get("meta") or {}
    for inner in meta.get("innerInstructions") or []:
        for instruction in inner.get("instructions") or []:
            if isinstance(instruction, dict):
                results.append(
                    (instruction, _instruction_program_id(instruction, keys))
                )
    return results


def _decoded_payloads(data: object) -> list[bytes]:
    """Decode instruction data from RPC or test representations."""
    if data is None:
        return []
    if isinstance(data, (bytes, bytearray)):
        return [bytes(data)]
    if isinstance(data, list):
        try:
            return [bytes(data)]
        except (TypeError, ValueError):
            return []
    if not isinstance(data, str):
        return []

    text = data.strip()
    if not text:
        return []

    candidates: list[bytes] = []
    decoders = (
        lambda value: base58_decode(value),
        lambda value: base64.b64decode(value, validate=True),
        bytes.fromhex,
    )
    for decoder in decoders:
        try:
            decoded = decoder(text)
        except Exception:
            continue
        if decoded and decoded not in candidates:
            candidates.append(decoded)
    return candidates


def _invoked_dex_programs(
    transaction: dict[str, Any],
) -> tuple[list[str], list[str]]:
    logs = (transaction.get("meta") or {}).get("logMessages") or []
    invoked: set[str] = set()
    for program_id, _name in DEX_PROGRAM_ORDER:
        if any(f"Program {program_id} invoke" in log for log in logs):
            invoked.add(program_id)
    for _instruction, program_id in _iter_instructions(transaction):
        if program_id in DEX_PROGRAMS:
            invoked.add(program_id)
    ordered = [
        (program_id, name)
        for program_id, name in DEX_PROGRAM_ORDER
        if program_id in invoked
    ]
    return [program_id for program_id, _ in ordered], [
        name for _, name in ordered
    ]


def _has_swap_evidence(
    transaction: dict[str, Any],
    dex_program_ids: list[str],
) -> bool:
    logs = (transaction.get("meta") or {}).get("logMessages") or []
    for log in logs:
        lowered = log.lower()
        if "instruction:" in lowered and "swap" in lowered:
            return True
    if RAYDIUM_AMM_PROGRAM_ID in dex_program_ids:
        for instruction, program_id in _iter_instructions(transaction):
            if program_id != RAYDIUM_AMM_PROGRAM_ID:
                continue
            for payload in _decoded_payloads(instruction.get("data")):
                if payload[0] in _RAYDIUM_AMM_SWAP_TAGS:
                    return True
    return False


def _raw_amount(item: dict[str, Any]) -> int:
    try:
        return int((item.get("uiTokenAmount") or {}).get("amount", 0))
    except (TypeError, ValueError):
        return 0


def _decimals(item: dict[str, Any]) -> int:
    try:
        return int((item.get("uiTokenAmount") or {}).get("decimals", 0))
    except (TypeError, ValueError):
        return 0


def _wallet_token_deltas(
    transaction: dict[str, Any], wallet_address: str
) -> dict[str, tuple[int, int]]:
    meta = transaction.get("meta") or {}
    pre_amounts: dict[tuple[Any, str], int] = {}
    post_amounts: dict[tuple[Any, str], int] = {}
    decimals_by_mint: dict[str, int] = {}

    for item in meta.get("preTokenBalances") or []:
        if item.get("owner") != wallet_address:
            continue
        mint = item.get("mint")
        if not mint:
            continue
        pre_amounts[(item.get("accountIndex"), mint)] = _raw_amount(item)
        decimals_by_mint[mint] = _decimals(item)

    for item in meta.get("postTokenBalances") or []:
        if item.get("owner") != wallet_address:
            continue
        mint = item.get("mint")
        if not mint:
            continue
        post_amounts[(item.get("accountIndex"), mint)] = _raw_amount(item)
        decimals_by_mint[mint] = _decimals(item)

    deltas: dict[str, int] = {}
    for key in set(pre_amounts) | set(post_amounts):
        delta = post_amounts.get(key, 0) - pre_amounts.get(key, 0)
        if delta:
            deltas[key[1]] = deltas.get(key[1], 0) + delta
    return {
        mint: (delta, decimals_by_mint.get(mint, 0))
        for mint, delta in deltas.items()
        if delta
    }


def _native_balance_delta(
    transaction: dict[str, Any], wallet_address: str
) -> int:
    keys = _account_keys(transaction)
    try:
        wallet_index = keys.index(wallet_address)
    except ValueError:
        return 0
    meta = transaction.get("meta") or {}
    pre_balances = meta.get("preBalances") or []
    post_balances = meta.get("postBalances") or []
    if wallet_index >= len(pre_balances) or wallet_index >= len(post_balances):
        return 0
    return int(post_balances[wallet_index]) - int(pre_balances[wallet_index])


def get_dex_trade(
    transaction: dict[str, Any], wallet_address: str
) -> dict[str, Any] | None:
    """Return a direct-DEX SOL swap summary for one wallet, or None."""
    meta = transaction.get("meta") or {}
    if meta.get("err") is not None:
        return None

    dex_program_ids, program_names = _invoked_dex_programs(transaction)
    if not dex_program_ids:
        return None
    if not _has_swap_evidence(transaction, dex_program_ids):
        return None

    token_deltas = _wallet_token_deltas(transaction, wallet_address)
    if not token_deltas:
        return None

    non_wsol = {
        mint: (delta, decimals)
        for mint, (delta, decimals) in token_deltas.items()
        if mint != WSOL_MINT and delta != 0
    }
    # One non-WSOL mint keeps the classification unambiguous and rejects
    # token-to-token swaps and liquidity operations that move two token mints.
    if len(non_wsol) != 1:
        return None
    mint, (token_raw_delta, decimals) = next(iter(non_wsol.items()))

    wsol_raw, wsol_decimals = token_deltas.get(WSOL_MINT, (0, 9))
    wsol_lamports = int(
        Decimal(wsol_raw) * (Decimal(10) ** (9 - wsol_decimals))
    )
    native_delta = _native_balance_delta(transaction, wallet_address)
    fee_lamports = max(int(meta.get("fee") or 0), 0)
    keys = _account_keys(transaction)
    fee_payer = keys[0] if keys else None
    # Net SOL wealth change from the swap alone: native SOL plus any WSOL
    # token balance, adding back the network fee only when this wallet paid it.
    sol_delta_lamports = native_delta + wsol_lamports
    if fee_payer == wallet_address:
        sol_delta_lamports += fee_lamports
    if sol_delta_lamports == 0:
        return None

    if sol_delta_lamports < 0:
        if token_raw_delta <= 0:
            return None
        side = "buy"
    else:
        if token_raw_delta >= 0:
            return None
        side = "sell"

    token_amount = Decimal(token_raw_delta) / (Decimal(10) ** decimals)
    sol_amount = _lamports_to_sol(abs(sol_delta_lamports))
    return {
        "side": side,
        "mint": mint,
        "sol_amount": sol_amount,
        "token_amount": token_amount,
        "token_decimals": decimals,
        "tx_fee_sol": _lamports_to_sol(fee_lamports),
        "program": "+".join(program_names),
    }
