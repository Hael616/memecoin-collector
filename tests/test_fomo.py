import json
from pathlib import Path

from app.database.wallets import (
    WalletRepository,
    import_fomo_wallets,
    load_fomo_wallets,
    watched_wallets,
)


def write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def test_load_fomo_wallets_json_list_and_metadata(tmp_path: Path):
    path = write(
        tmp_path / "wallets.json",
        json.dumps(
            [
                "wallet-a",
                {
                    "address": "wallet-b",
                    "label": "caller",
                    "metadata": {"source_id": "42"},
                },
                {"wallet": "wallet-c"},
                "wallet-a",
            ]
        ),
    )

    wallets = load_fomo_wallets(path)

    assert [wallet["address"] for wallet in wallets] == [
        "wallet-a",
        "wallet-b",
        "wallet-c",
    ]
    assert wallets[1]["label"] == "caller"
    assert wallets[1]["metadata"] == {"source_id": "42"}


def test_load_fomo_wallets_accepts_wrapped_json_and_lines(tmp_path: Path):
    wrapped = write(
        tmp_path / "wrapped.json",
        json.dumps({"wallets": [{"address": "wallet-a"}]}),
    )
    lines = write(
        tmp_path / "wallets.txt",
        "# comment\nwallet-a\nwallet-b,label-b\n",
    )

    assert load_fomo_wallets(wrapped) == [{"address": "wallet-a"}]
    wallets = load_fomo_wallets(lines)
    assert [wallet["address"] for wallet in wallets] == [
        "wallet-a",
        "wallet-b",
    ]
    assert wallets[1]["label"] == "label-b"


def test_import_fomo_wallets_and_merge_with_seed(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = WalletRepository(database)

    imported = import_fomo_wallets(
        database,
        [
            {"address": "wallet-a", "label": "caller", "metadata": {"x": 1}},
            {"address": "wallet-b"},
        ],
    )

    assert imported == 2
    assert repository.get_wallet_addresses() == ["wallet-a", "wallet-b"]
    assert watched_wallets(database, ("seed", "wallet-a")) == (
        "seed",
        "wallet-a",
        "wallet-b",
    )

    wallet = repository.get_wallets()[0]
    assert wallet["label"] == "caller"
    assert wallet["metadata"] == {"x": 1}
    assert wallet["enabled"] is True


def test_disable_wallet_removes_it_from_enabled_list(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = WalletRepository(database)
    repository.save_wallet("wallet-a")

    assert repository.disable_wallet("wallet-a") is True
    assert repository.get_wallet_addresses() == []
    assert len(repository.get_wallets(enabled_only=False)) == 1
