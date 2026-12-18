"""Per-wallet trade and post-entry performance table.

The existing report CLIs answer one question at a time and aggregate across
all configured wallets. This command prints one row per configured wallet so
PnL, trade counts, open positions, and observation coverage can be compared
side by side without exposing wallet addresses.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.analytics.wallet_stats import load_performance as load_wallet_performance
from app.config import DATABASE_PATH, WALLET_ADDRESSES
from app.observation.performance import (
    load_performance as load_post_performance,
)


@dataclass(frozen=True)
class WalletRow:
    label: str
    buys: int
    sells: int
    round_trips: int
    wins: int
    losses: int
    pnl_sol: Decimal
    pnl_pct: Decimal | None
    open_positions: int
    unmatched_sells: int
    entries: int
    priced_entries: int
    complete_windows: int
    final_mean_pct: Decimal | None
    final_median_pct: Decimal | None
    mfe_mean_pct: Decimal | None
    mae_mean_pct: Decimal | None
    post_win_rate_pct: Decimal | None
    exited_before_window: int

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "wallet": self.label,
            "buys": self.buys,
            "sells": self.sells,
            "round_trips": self.round_trips,
            "wins": self.wins,
            "losses": self.losses,
            "realized_pnl_sol": str(self.pnl_sol),
            "realized_pnl_pct": _str(self.pnl_pct),
            "open_positions": self.open_positions,
            "unmatched_sells": self.unmatched_sells,
            "entries": self.entries,
            "priced_entries": self.priced_entries,
            "complete_windows": self.complete_windows,
            "final_return_mean_pct": _str(self.final_mean_pct),
            "final_return_median_pct": _str(self.final_median_pct),
            "mfe_mean_pct": _str(self.mfe_mean_pct),
            "mae_mean_pct": _str(self.mae_mean_pct),
            "win_rate_pct": _str(self.post_win_rate_pct),
            "exited_before_window": self.exited_before_window,
        }


def build_rows(
    database_path: str,
    wallets: Sequence[str] | None = None,
    *,
    read_only: bool = False,
) -> list[WalletRow]:
    wallets = wallets or WALLET_ADDRESSES
    rows: list[WalletRow] = []
    for index, wallet in enumerate(wallets, start=1):
        wallet_performance = load_wallet_performance(
            database_path, wallet, read_only=read_only
        )
        post = load_post_performance(
            database_path, wallet, read_only=read_only
        )
        rows.append(
            WalletRow(
                label=f"wallet_{index}",
                buys=sum(mint.buy_count for mint in wallet_performance.mints),
                sells=sum(mint.sell_count for mint in wallet_performance.mints),
                round_trips=len(wallet_performance.round_trips),
                wins=wallet_performance.win_count,
                losses=wallet_performance.loss_count,
                pnl_sol=wallet_performance.realized_pnl_sol,
                pnl_pct=wallet_performance.realized_pnl_pct,
                open_positions=len(wallet_performance.open_positions),
                unmatched_sells=len(wallet_performance.unmatched_sells),
                entries=len(post.entries),
                priced_entries=len(post.priced_entries),
                complete_windows=len(post.complete_entries),
                final_mean_pct=post.mean_final_return_pct,
                final_median_pct=post.median_final_return_pct,
                mfe_mean_pct=post.mean_max_return_pct,
                mae_mean_pct=post.mean_min_return_pct,
                post_win_rate_pct=post.win_rate_pct,
                exited_before_window=post.exited_count,
            )
        )
    return rows


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _format_sol(value: Decimal) -> str:
    return f"{value:+.9f}"


def format_tables(rows: Sequence[WalletRow]) -> str:
    lines: list[str] = [
        "| Wallet | Buys | Sells | Round trips | W/L | Realized PnL | PnL % | Open | Unmatched |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        lines.append(
            f"| {row.label} | {row.buys} | {row.sells} | {row.round_trips} | "
            f"{row.wins}/{row.losses} | {_format_sol(row.pnl_sol)} | "
            f"{_format_pct(row.pnl_pct)} | {row.open_positions} | "
            f"{row.unmatched_sells} |"
        )

    lines.extend(
        [
            "",
            "| Wallet | Entries | Priced | Complete | Final mean | Final median | "
            "MFE mean | MAE mean | Win rate | Exited early |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for row in rows:
        lines.append(
            f"| {row.label} | {row.entries} | {row.priced_entries} | "
            f"{row.complete_windows} | {_format_pct(row.final_mean_pct)} | "
            f"{_format_pct(row.final_median_pct)} | "
            f"{_format_pct(row.mfe_mean_pct)} | "
            f"{_format_pct(row.mae_mean_pct)} | "
            f"{_format_pct(row.post_win_rate_pct)} | "
            f"{row.exited_before_window} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Per-wallet trade and post-entry performance table."
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Path to the SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of Markdown tables.",
    )
    args = parser.parse_args(argv)

    rows = build_rows(args.database)
    if args.as_json:
        print(json.dumps([row.to_dict() for row in rows], indent=2))
    else:
        print(format_tables(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
