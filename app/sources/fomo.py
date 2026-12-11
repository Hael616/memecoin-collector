"""Import Fomo-discovered wallets into the local registry."""

from __future__ import annotations

import argparse
import json
from typing import Any

from app.config import DATABASE_PATH
from app.database.wallets import (
    WalletRepository,
    import_fomo_wallets,
    load_fomo_wallets,
)


def _summary(wallets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "index": index,
            "label": wallet.get("label"),
            "source": "fomo",
            "has_metadata": wallet.get("metadata") is not None,
        }
        for index, wallet in enumerate(wallets, 1)
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Admit Fomo-discovered wallets into the local registry."
    )
    parser.add_argument(
        "--file",
        required=False,
        help=(
            "JSON or line-based wallet file. JSON accepts strings or objects "
            "with address/wallet and optional label/metadata."
        ),
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Path to the SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse the file without writing to the registry.",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_wallets",
        help="List registered wallets without addresses.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON.",
    )
    args = parser.parse_args(argv)

    if args.list_wallets:
        wallets = WalletRepository(args.database).get_wallets()
        payload = [
            {
                "index": index,
                "label": wallet.get("label"),
                "source": wallet.get("source"),
                "discovered_at": wallet.get("discovered_at"),
                "enabled": wallet.get("enabled"),
            }
            for index, wallet in enumerate(wallets, 1)
        ]
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            for item in payload:
                print(
                    f"wallet_{item['index']} source={item['source']} "
                    f"label={item['label']} enabled={item['enabled']}"
                )
        return 0

    if not args.file:
        parser.error("--file is required unless --list is used")

    wallets = load_fomo_wallets(args.file)
    if args.dry_run:
        payload = _summary(wallets)
        if args.as_json:
            print(json.dumps(payload, indent=2))
        else:
            print(f"Parsed {len(wallets)} wallets; dry run, nothing written")
        return 0

    imported = import_fomo_wallets(args.database, wallets)
    print(f"Imported {imported} of {len(wallets)} discovered wallets")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
