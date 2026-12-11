"""Replay stored raw transactions through the current parser.

Raw evidence is persisted separately from normalized trades so parser fixes can
be evaluated without refetching. Replay writes to a separate database by
default and never mutates the source history.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.config import DATABASE_PATH, WALLET_ADDRESSES
from app.database.repositories import TradeRepository
from app.detection.sol_parser import PARSER_VERSION, get_trade_summary
from app.models.trade import Trade


@dataclass(frozen=True)
class ReplayReport:
    raw_count: int
    classified: int
    skipped: int
    unchanged: int
    changed: int
    new: int
    missing_raw: int
    changed_signatures: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "parser_version": PARSER_VERSION,
            "raw_count": self.raw_count,
            "classified": self.classified,
            "skipped": self.skipped,
            "unchanged": self.unchanged,
            "changed": self.changed,
            "new": self.new,
            "missing_raw": self.missing_raw,
            "changed_signatures": list(self.changed_signatures),
        }


def _trade_fields(trade: Trade) -> tuple[Any, ...]:
    return (
        trade.side,
        trade.mint,
        trade.token_amount,
        trade.gross_sol,
        trade.fee_sol,
        trade.net_sol,
        trade.tx_fee_sol,
    )


def replay_transactions(
    source_database: str,
    target_database: str | None,
    *,
    wallets: Sequence[str] | None = None,
    since: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> ReplayReport:
    if not dry_run and target_database is None:
        raise ValueError("target_database is required unless dry_run is set")
    if (
        target_database is not None
        and os.path.abspath(source_database) == os.path.abspath(target_database)
    ):
        raise ValueError("source and target databases must differ")

    source = TradeRepository(source_database)
    raw_transactions = source.get_raw_transactions(since=since, limit=limit)
    source_trades = {
        (trade.signature, trade.wallet): trade for trade in source.get_trades()
    }
    target = (
        None
        if dry_run
        else TradeRepository(str(target_database))
    )
    wallet_list = tuple(wallets) if wallets else WALLET_ADDRESSES

    classified = 0
    skipped = 0
    unchanged = 0
    changed = 0
    new = 0
    changed_signatures: list[str] = []

    for raw in raw_transactions:
        summaries: list[dict[str, Any]] = []
        for wallet in wallet_list:
            candidate = get_trade_summary(
                raw.transaction, wallet, signature=raw.signature
            )
            if candidate is not None and candidate.get("mint"):
                summaries.append(candidate)

        settled = [
            summary
            for summary in summaries
            if not (
                summary.get("gross_sol") is not None
                and summary.get("net_sol") is not None
                and summary["gross_sol"] <= 0
                and summary["net_sol"] <= 0
            )
        ]
        if not settled:
            skipped += 1
            continue

        for summary in settled:
            classified += 1
            trade = Trade.from_summary(summary)
            key = (trade.signature, trade.wallet)
            previous = source_trades.get(key)
            if previous is None:
                new += 1
            elif _trade_fields(previous) == _trade_fields(trade):
                unchanged += 1
            else:
                changed += 1
                changed_signatures.append(raw.signature)

            if target is not None:
                target.save_trade(trade)

    raw_signatures = {raw.signature for raw in raw_transactions}
    missing_raw = sum(
        1
        for signature, _wallet in source_trades
        if signature not in raw_signatures
    )
    return ReplayReport(
        raw_count=len(raw_transactions),
        classified=classified,
        skipped=skipped,
        unchanged=unchanged,
        changed=changed,
        new=new,
        missing_raw=missing_raw,
        changed_signatures=tuple(dict.fromkeys(changed_signatures)),
    )


def format_report(report: ReplayReport) -> str:
    lines = [
        f"Parser version: {PARSER_VERSION}",
        f"Raw transactions: {report.raw_count}",
        f"Classified trades: {report.classified}",
        f"Skipped: {report.skipped}",
        f"Compared to source: {report.unchanged} unchanged, "
        f"{report.changed} changed, {report.new} new",
        f"Source trades without raw evidence: {report.missing_raw}",
    ]
    if report.changed_signatures:
        lines.append("Changed signatures:")
        for signature in report.changed_signatures[:20]:
            lines.append(f"  {signature}")
        if len(report.changed_signatures) > 20:
            lines.append(
                f"  ... {len(report.changed_signatures) - 20} more"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay stored raw Solana transactions through the parser."
    )
    parser.add_argument(
        "--source-database",
        default=DATABASE_PATH,
        help="Database containing raw_transactions.",
    )
    parser.add_argument(
        "--target-database",
        default=None,
        help="Fresh database for replayed normalized trades.",
    )
    parser.add_argument(
        "--wallet",
        action="append",
        default=None,
        help="Wallet to attribute; repeatable. Defaults to configured wallets.",
    )
    parser.add_argument(
        "--since",
        type=int,
        default=None,
        help="Only replay transactions with block_time >= this Unix time.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Maximum number of raw transactions to replay.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse and compare without writing a target database.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON.",
    )
    args = parser.parse_args(argv)

    report = replay_transactions(
        args.source_database,
        args.target_database,
        wallets=args.wallet,
        since=args.since,
        limit=args.limit,
        dry_run=args.dry_run,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
