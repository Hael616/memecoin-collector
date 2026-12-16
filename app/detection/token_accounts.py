"""Reconstruct wallet token-account balance deltas from transaction evidence.

RPC token-balance entries are the primary record of net token changes, but some
responses omit account owners and aggregator routes create short-lived token
accounts whose ownership is only visible in parsed token instructions. This
module infers account ownership from SPL Token, Token-2022, and Associated
Token Account instructions, sums net mint deltas across every account owned by
the wallet, and falls back to instruction flows for wallet accounts absent from
the RPC token-balance arrays. Accounts still owned by unknown parties are
ignored rather than guessed.
"""

from __future__ import annotations

from typing import Any, Iterator

from app.config import WSOL_MINT


def account_keys(transaction: dict[str, Any]) -> list[str]:
    """Return static and lookup-loaded account keys in transaction order."""
    message = transaction.get("message") or (
        transaction.get("transaction") or {}
    ).get("message") or {}
    keys: list[str] = []
    for key in message.get("accountKeys") or []:
        public_key = key.get("pubkey") if isinstance(key, dict) else key
        if public_key:
            keys.append(str(public_key))
    loaded = (transaction.get("meta") or {}).get("loadedAddresses") or {}
    for key in loaded.get("writable") or []:
        if key:
            keys.append(str(key))
    for key in loaded.get("readonly") or []:
        if key:
            keys.append(str(key))
    return keys


def _iter_parsed_instructions(
    transaction: dict[str, Any],
) -> Iterator[dict[str, Any]]:
    message = transaction.get("message") or (
        transaction.get("transaction") or {}
    ).get("message") or {}
    instructions = list(message.get("instructions") or [])
    meta = transaction.get("meta") or {}
    for block in meta.get("innerInstructions") or []:
        instructions.extend(block.get("instructions") or [])
    for instruction in instructions:
        if not isinstance(instruction, dict):
            continue
        parsed = instruction.get("parsed")
        if isinstance(parsed, dict):
            yield parsed


def _read_int(value: object) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _account_ref(entry: dict[str, Any], keys: list[str]) -> str:
    index = entry.get("accountIndex")
    if isinstance(index, int) and 0 <= index < len(keys):
        return keys[index]
    return f"index:{index}"


def _instruction_amount(info: dict[str, Any], *, checked: bool) -> int | None:
    if checked:
        token_amount = info.get("tokenAmount") or {}
        return _read_int(token_amount.get("amount"))
    return _read_int(info.get("amount"))


def wallet_token_deltas(
    transaction: dict[str, Any], wallet_address: str
) -> dict[str, tuple[int, int]]:
    """Return ``mint -> (signed_raw_delta, decimals)`` for one wallet.

    Explicit RPC ``owner`` fields always win over instruction inference. When
    an owner is missing, the account can be attributed from token-account
    initialization, associated-token-account creation, close-account ownership,
    or a transfer/burn authority. Temporary accounts with zero net balance are
    ignored, so internal route legs do not double-count the wallet's real
    persistent balance change. If an owned account is absent from the RPC
    balance arrays, its parsed transfer/mint/burn flow is used for non-WSOL
    mints; WSOL routes rely on native SOL settlement because ``syncNative``
    credits are not represented as token transfers.
    """
    meta = transaction.get("meta") or {}
    keys = account_keys(transaction)
    pre_amounts: dict[tuple[str, str], int] = {}
    post_amounts: dict[tuple[str, str], int] = {}
    explicit_owners: dict[str, str] = {}
    ambiguous_owners: set[str] = set()
    account_mints: dict[str, str] = {}
    ambiguous_mints: set[str] = set()
    decimals_by_mint: dict[str, int] = {}

    def record_owner(ref: str, owner: object) -> None:
        if not isinstance(owner, str) or not owner:
            return
        existing = explicit_owners.get(ref)
        if existing is None and ref not in explicit_owners:
            explicit_owners[ref] = owner
        elif existing != owner:
            ambiguous_owners.add(ref)

    def record_mint(ref: str, mint: object) -> None:
        if not isinstance(mint, str) or not mint:
            return
        existing = account_mints.get(ref)
        if existing is None and ref not in account_mints:
            account_mints[ref] = mint
        elif existing != mint:
            ambiguous_mints.add(ref)

    def record_decimals(mint: object, decimals: object) -> None:
        parsed = _read_int(decimals)
        if isinstance(mint, str) and parsed is not None:
            decimals_by_mint.setdefault(mint, parsed)

    def collect_balances(entries: list[dict[str, Any]], target: dict) -> None:
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            mint = entry.get("mint")
            if not isinstance(mint, str) or not mint:
                continue
            ref = _account_ref(entry, keys)
            token_amount = entry.get("uiTokenAmount") or {}
            amount = _read_int(token_amount.get("amount")) or 0
            target[(ref, mint)] = target.get((ref, mint), 0) + amount
            record_owner(ref, entry.get("owner"))
            record_mint(ref, mint)
            record_decimals(mint, token_amount.get("decimals"))

    collect_balances(meta.get("preTokenBalances") or [], pre_amounts)
    collect_balances(meta.get("postTokenBalances") or [], post_amounts)

    inferred_owners: dict[str, str] = {}
    flow_deltas: dict[str, int] = {}
    unsupported_flow_accounts: set[str] = set()

    def infer_owner(account: object, owner: object) -> None:
        if not isinstance(account, str) or not account:
            return
        if not isinstance(owner, str) or not owner:
            return
        inferred_owners.setdefault(account, owner)

    def add_flow(account: object, delta: int | None) -> None:
        if not isinstance(account, str) or not account or delta is None:
            return
        flow_deltas[account] = flow_deltas.get(account, 0) + delta

    for parsed in _iter_parsed_instructions(transaction):
        instruction_type = parsed.get("type")
        info = parsed.get("info")
        if not isinstance(info, dict):
            continue

        if instruction_type in {
            "initializeAccount",
            "initializeAccount2",
            "initializeAccount3",
        }:
            account = info.get("account")
            infer_owner(account, info.get("owner"))
            record_mint(account, info.get("mint"))
        elif instruction_type in {"create", "createIdempotent"}:
            account = info.get("account")
            infer_owner(account, info.get("wallet") or info.get("owner"))
            record_mint(account, info.get("mint"))
        elif instruction_type in {
            "transfer",
            "transferChecked",
            "transferCheckedWithFee",
        }:
            if instruction_type == "transfer" and "amount" not in info:
                # System transfers use lamports, not token amounts.
                continue
            checked = instruction_type != "transfer"
            source = info.get("source")
            destination = info.get("destination")
            mint = info.get("mint")
            record_mint(source, mint)
            record_mint(destination, mint)
            token_amount = info.get("tokenAmount") or {}
            record_decimals(mint, token_amount.get("decimals"))
            infer_owner(source, info.get("sourceOwner") or info.get("authority"))
            if info.get("destinationOwner"):
                infer_owner(destination, info.get("destinationOwner"))
            amount = _instruction_amount(info, checked=checked)
            add_flow(source, -amount if amount is not None else None)
            add_flow(destination, amount)
        elif instruction_type in {"burn", "burnChecked"}:
            account = info.get("account") or info.get("source")
            mint = info.get("mint")
            record_mint(account, mint)
            owner = (
                info.get("accountOwner")
                or info.get("owner")
                or info.get("authority")
            )
            infer_owner(account, owner)
            token_amount = info.get("tokenAmount") or {}
            record_decimals(mint, token_amount.get("decimals"))
            amount = _instruction_amount(
                info, checked=instruction_type == "burnChecked"
            )
            add_flow(account, -amount if amount is not None else None)
        elif instruction_type == "closeAccount":
            infer_owner(info.get("account"), info.get("owner"))
        elif instruction_type in {"mintTo", "mintToChecked"}:
            account = info.get("account") or info.get("destination")
            mint = info.get("mint")
            record_mint(account, mint)
            token_amount = info.get("tokenAmount") or {}
            record_decimals(mint, token_amount.get("decimals"))
            amount = _instruction_amount(
                info, checked=instruction_type == "mintToChecked"
            )
            add_flow(account, amount)
        elif instruction_type == "syncNative":
            account = info.get("account")
            if isinstance(account, str) and account:
                unsupported_flow_accounts.add(account)

    deltas: dict[str, tuple[int, int]] = {}

    def add_delta(mint: str, delta: int) -> None:
        if delta == 0:
            return
        decimals = decimals_by_mint.get(mint, 0)
        previous_delta, _previous_decimals = deltas.get(mint, (0, decimals))
        deltas[mint] = (previous_delta + delta, decimals)

    meta_accounts: set[str] = set()
    for ref, mint in set(pre_amounts) | set(post_amounts):
        meta_accounts.add(ref)
        delta = post_amounts.get((ref, mint), 0) - pre_amounts.get(
            (ref, mint), 0
        )
        if delta == 0 or ref in ambiguous_owners:
            continue
        if ref in explicit_owners:
            owner = explicit_owners[ref]
        else:
            owner = inferred_owners.get(ref)
        if owner == wallet_address:
            add_delta(mint, delta)

    for ref, delta in flow_deltas.items():
        if (
            delta == 0
            or ref in meta_accounts
            or ref in ambiguous_owners
            or ref in unsupported_flow_accounts
            or ref in ambiguous_mints
        ):
            continue
        if ref in explicit_owners:
            owner = explicit_owners[ref]
        else:
            owner = inferred_owners.get(ref)
        if owner != wallet_address:
            continue
        mint = account_mints.get(ref)
        # WSOL balances are settled through the wallet's native SOL delta;
        # temporary wrapped-SOL accounts have no parsed token-flow credit for
        # syncNative, so synthesizing a WSOL delta here would double count.
        if not mint or mint == WSOL_MINT:
            continue
        add_delta(mint, delta)
    return {mint: value for mint, value in deltas.items() if value[0] != 0}
