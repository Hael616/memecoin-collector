"""Fomo wallet discovery admission.

Fomo is a discovery/enrichment source, not a trade source. Discovered wallets
are stored in a local registry and merged into the same on-chain monitor; every
trade is still verified from Solana transactions.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database.connection import get_connection


class WalletRepository:
    def __init__(self, database_path: str):
        self.database_path = database_path
        self._create_table()

    def _create_table(self) -> None:
        with get_connection(self.database_path) as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS wallets (
                    address TEXT PRIMARY KEY,
                    label TEXT,
                    source TEXT NOT NULL,
                    metadata_json TEXT,
                    discovered_at TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1
                )
                """
            )

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        try:
            metadata = (
                json.loads(row["metadata_json"])
                if row["metadata_json"]
                else None
            )
        except (TypeError, ValueError):
            metadata = None
        return {
            "address": row["address"],
            "label": row["label"],
            "source": row["source"],
            "metadata": metadata,
            "discovered_at": row["discovered_at"],
            "enabled": bool(row["enabled"]),
        }

    def save_wallet(
        self,
        address: str,
        *,
        label: str | None = None,
        source: str = "fomo",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        discovered_at = datetime.now(timezone.utc).isoformat()
        with get_connection(self.database_path) as connection:
            cursor = connection.execute(
                """
                INSERT INTO wallets (
                    address, label, source, metadata_json,
                    discovered_at, enabled
                ) VALUES (?, ?, ?, ?, ?, 1)
                ON CONFLICT(address) DO UPDATE SET
                    label = excluded.label,
                    source = excluded.source,
                    metadata_json = excluded.metadata_json,
                    enabled = 1
                """,
                (
                    address,
                    label,
                    source,
                    json.dumps(metadata) if metadata is not None else None,
                    discovered_at,
                ),
            )
            return cursor.rowcount > 0

    def get_wallets(self, *, enabled_only: bool = True) -> list[dict[str, Any]]:
        query = "SELECT * FROM wallets"
        if enabled_only:
            query += " WHERE enabled = 1"
        query += " ORDER BY discovered_at, address"
        with get_connection(self.database_path) as connection:
            rows = connection.execute(query).fetchall()
        return [self._row(row) for row in rows]

    def get_wallet_addresses(self, *, enabled_only: bool = True) -> list[str]:
        return [
            wallet["address"]
            for wallet in self.get_wallets(enabled_only=enabled_only)
        ]

    def disable_wallet(self, address: str) -> bool:
        with get_connection(self.database_path) as connection:
            cursor = connection.execute(
                "UPDATE wallets SET enabled = 0 WHERE address = ?",
                (address,),
            )
            return cursor.rowcount > 0


def load_fomo_wallets(path: str | Path) -> list[dict[str, Any]]:
    """Read wallet discovery entries from a JSON or line-based file."""
    file_path = Path(path)
    text = file_path.read_text().strip()
    if not text:
        return []

    wallets: list[dict[str, Any]] = []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None

    if isinstance(payload, dict):
        payload = payload.get("wallets", [])
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, str):
                wallets.append({"address": item.strip()})
            elif isinstance(item, dict):
                address = item.get("address") or item.get("wallet")
                if not address:
                    continue
                wallet: dict[str, Any] = {
                    "address": str(address).strip()
                }
                label = item.get("label") or item.get("name")
                if label:
                    wallet["label"] = label
                if item.get("metadata") is not None:
                    wallet["metadata"] = item["metadata"]
                wallets.append(wallet)
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = [part.strip() for part in line.split(",", 1)]
            wallet = {"address": parts[0]}
            if len(parts) > 1 and parts[1]:
                wallet["label"] = parts[1]
            wallets.append(wallet)

    deduped: dict[str, dict[str, Any]] = {}
    for wallet in wallets:
        address = wallet["address"]
        if address:
            deduped[address] = wallet
    return list(deduped.values())


def import_fomo_wallets(
    database_path: str, wallets: list[dict[str, Any]]
) -> int:
    repository = WalletRepository(database_path)
    imported = 0
    for wallet in wallets:
        if repository.save_wallet(
            wallet["address"],
            label=wallet.get("label"),
            source="fomo",
            metadata=wallet.get("metadata"),
        ):
            imported += 1
    return imported


def watched_wallets(
    database_path: str,
    seed: tuple[str, ...],
) -> tuple[str, ...]:
    """Merge configured seed wallets with discovered, enabled wallets."""
    merged: list[str] = []
    for address in seed:
        if address and address not in merged:
            merged.append(address)
    for address in WalletRepository(database_path).get_wallet_addresses():
        if address not in merged:
            merged.append(address)
    return tuple(merged)
