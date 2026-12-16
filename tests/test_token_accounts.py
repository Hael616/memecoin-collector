from app.detection.token_accounts import account_keys, wallet_token_deltas

WALLET = "route-wallet"
OTHER_OWNER = "other-owner"
MINT = "route-mint"
POOL_VAULT = "pool-vault"
POOL_AUTHORITY = "pool-authority"
TEMP_ACCOUNT = "temp-token-account"
WALLET_ACCOUNT = "wallet-token-account"
SECOND_ACCOUNT = "second-wallet-account"


def balance_entry(
    account_index: int,
    amount: int,
    *,
    mint: str = MINT,
    decimals: int = 6,
    owner: str | None = None,
) -> dict:
    entry = {
        "accountIndex": account_index,
        "mint": mint,
        "uiTokenAmount": {
            "amount": str(amount),
            "decimals": decimals,
        },
    }
    if owner is not None:
        entry["owner"] = owner
    return entry


def parsed_instruction(parsed: dict) -> dict:
    return {
        "program": "spl-token",
        "programId": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "parsed": parsed,
    }


def transfer_checked(
    source: str,
    destination: str,
    authority: str,
    amount: int,
    *,
    mint: str = MINT,
    decimals: int = 6,
) -> dict:
    return parsed_instruction(
        {
            "type": "transferChecked",
            "info": {
                "source": source,
                "destination": destination,
                "authority": authority,
                "mint": mint,
                "tokenAmount": {
                    "amount": str(amount),
                    "decimals": decimals,
                },
            },
        }
    )


def build_transaction(
    *,
    keys: list[str],
    pre_balances: list[dict],
    post_balances: list[dict],
    instructions: list[dict] | None = None,
    inner_instructions: list[dict] | None = None,
    loaded_addresses: dict | None = None,
) -> dict:
    meta = {
        "err": None,
        "preTokenBalances": pre_balances,
        "postTokenBalances": post_balances,
        "innerInstructions": [
            {"index": 0, "instructions": inner_instructions or []}
        ],
    }
    if loaded_addresses is not None:
        meta["loadedAddresses"] = loaded_addresses
    return {
        "meta": meta,
        "message": {
            "accountKeys": keys,
            "instructions": instructions or [],
        },
    }


def test_ownerless_entries_reconstruct_from_associated_account_and_skip_temp_double_count():
    transaction = build_transaction(
        keys=[WALLET, POOL_VAULT, TEMP_ACCOUNT, WALLET_ACCOUNT],
        pre_balances=[
            balance_entry(1, 5_000_000),
            balance_entry(3, 0),
        ],
        post_balances=[
            balance_entry(1, 2_500_000),
            balance_entry(3, 2_500_000),
        ],
        instructions=[
            {
                "program": "spl-associated-token-account",
                "parsed": {
                    "type": "createIdempotent",
                    "info": {
                        "account": WALLET_ACCOUNT,
                        "mint": MINT,
                        "wallet": WALLET,
                    },
                },
            }
        ],
        inner_instructions=[
            parsed_instruction(
                {
                    "type": "initializeAccount3",
                    "info": {
                        "account": TEMP_ACCOUNT,
                        "mint": MINT,
                        "owner": WALLET,
                    },
                }
            ),
            transfer_checked(
                POOL_VAULT, TEMP_ACCOUNT, POOL_AUTHORITY, 2_500_000
            ),
            transfer_checked(TEMP_ACCOUNT, WALLET_ACCOUNT, WALLET, 2_500_000),
        ],
    )

    deltas = wallet_token_deltas(transaction, WALLET)

    assert deltas == {MINT: (2_500_000, 6)}


def test_ownerless_sell_uses_transfer_authority_for_source_account():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, POOL_VAULT],
        pre_balances=[balance_entry(1, 2_000_000)],
        post_balances=[balance_entry(2, 2_000_000)],
        inner_instructions=[
            transfer_checked(WALLET_ACCOUNT, POOL_VAULT, WALLET, 2_000_000)
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (-2_000_000, 6)
    }


def test_explicit_owner_wins_over_delegate_transfer_authority():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, POOL_VAULT],
        pre_balances=[balance_entry(1, 100, owner=OTHER_OWNER)],
        post_balances=[],
        inner_instructions=[
            transfer_checked(WALLET_ACCOUNT, POOL_VAULT, WALLET, 100)
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {}


def test_close_account_and_initialize_ownership_are_reconstructed():
    transaction = build_transaction(
        keys=[WALLET, TEMP_ACCOUNT],
        pre_balances=[balance_entry(1, 500_000)],
        post_balances=[],
        instructions=[
            parsed_instruction(
                {
                    "type": "initializeAccount2",
                    "info": {
                        "account": TEMP_ACCOUNT,
                        "mint": MINT,
                        "owner": WALLET,
                    },
                }
            )
        ],
        inner_instructions=[
            parsed_instruction(
                {
                    "type": "closeAccount",
                    "info": {
                        "account": TEMP_ACCOUNT,
                        "owner": WALLET,
                        "destination": WALLET,
                    },
                }
            )
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (-500_000, 6)
    }


def test_multiple_wallet_token_accounts_are_summed_by_mint():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, SECOND_ACCOUNT, POOL_VAULT],
        pre_balances=[
            balance_entry(1, 1_000_000),
            balance_entry(2, 500_000, owner=WALLET),
        ],
        post_balances=[
            balance_entry(1, 0),
            balance_entry(2, 1_600_000, owner=WALLET),
            balance_entry(3, 400_000),
        ],
        inner_instructions=[
            transfer_checked(WALLET_ACCOUNT, POOL_VAULT, WALLET, 1_000_000)
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (100_000, 6)
    }


def test_loaded_addresses_resolve_token_account_owner_inference():
    transaction = build_transaction(
        keys=[WALLET],
        pre_balances=[],
        post_balances=[balance_entry(1, 1_234_567, decimals=9)],
        instructions=[
            parsed_instruction(
                {
                    "type": "initializeAccount3",
                    "info": {
                        "account": "loaded-token-account",
                        "mint": MINT,
                        "owner": WALLET,
                    },
                }
            )
        ],
        loaded_addresses={"writable": ["loaded-token-account"]},
    )

    assert account_keys(transaction) == [WALLET, "loaded-token-account"]
    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (1_234_567, 9)
    }


def test_unknown_or_conflicting_owners_are_not_guessed():
    unresolved = build_transaction(
        keys=[WALLET, POOL_VAULT],
        pre_balances=[balance_entry(1, 1_000)],
        post_balances=[balance_entry(1, 2_000)],
    )
    conflicting = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT],
        pre_balances=[balance_entry(1, 1_000, owner=OTHER_OWNER)],
        post_balances=[balance_entry(1, 2_000, owner=WALLET)],
    )

    assert wallet_token_deltas(unresolved, WALLET) == {}
    assert wallet_token_deltas(conflicting, WALLET) == {}


def test_system_transfer_does_not_infer_token_account_ownership():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT],
        pre_balances=[],
        post_balances=[balance_entry(1, 1_000_000)],
        instructions=[
            {
                "program": "system",
                "parsed": {
                    "type": "transfer",
                    "info": {
                        "source": WALLET,
                        "destination": WALLET_ACCOUNT,
                        "lamports": 1_000_000,
                    },
                },
            }
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {}


def test_instruction_flows_reconstruct_owned_account_missing_from_metadata():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, POOL_VAULT],
        pre_balances=[],
        post_balances=[],
        instructions=[
            {
                "program": "spl-associated-token-account",
                "parsed": {
                    "type": "createIdempotent",
                    "info": {
                        "account": WALLET_ACCOUNT,
                        "mint": MINT,
                        "wallet": WALLET,
                    },
                },
            }
        ],
        inner_instructions=[
            transfer_checked(
                POOL_VAULT, WALLET_ACCOUNT, POOL_AUTHORITY, 2_500_000
            )
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (2_500_000, 6)
    }


def test_instruction_flow_sell_reconstructs_from_authority_without_metadata():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, POOL_VAULT],
        pre_balances=[],
        post_balances=[],
        inner_instructions=[
            transfer_checked(WALLET_ACCOUNT, POOL_VAULT, WALLET, 2_000_000)
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {
        MINT: (-2_000_000, 6)
    }


def test_metadata_delta_takes_precedence_over_instruction_flow():
    transaction = build_transaction(
        keys=[WALLET, WALLET_ACCOUNT, POOL_VAULT],
        pre_balances=[balance_entry(1, 1_000, owner=WALLET)],
        post_balances=[balance_entry(1, 1_100, owner=WALLET)],
        inner_instructions=[
            transfer_checked(WALLET_ACCOUNT, POOL_VAULT, WALLET, 300)
        ],
    )

    assert wallet_token_deltas(transaction, WALLET) == {MINT: (100, 6)}


def test_absent_wsol_token_flow_is_skipped_to_avoid_native_double_count():
    wsol_transaction = build_transaction(
        keys=[WALLET, TEMP_ACCOUNT, POOL_VAULT],
        pre_balances=[],
        post_balances=[],
        instructions=[
            parsed_instruction(
                {
                    "type": "initializeAccount3",
                    "info": {
                        "account": TEMP_ACCOUNT,
                        "mint": "So11111111111111111111111111111111111111112",
                        "owner": WALLET,
                    },
                }
            )
        ],
        inner_instructions=[
            transfer_checked(
                TEMP_ACCOUNT,
                POOL_VAULT,
                WALLET,
                1_000_000_000,
                mint="So11111111111111111111111111111111111111112",
                decimals=9,
            )
        ],
    )

    assert wallet_token_deltas(wsol_transaction, WALLET) == {}
