"""Run every report against the sanitized demo database without RPC access."""

from __future__ import annotations

import argparse
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.analytics.intelligence import build_intelligence, format_reports
from app.analytics.positions import (
    format_report as format_positions,
)
from app.analytics.positions import (
    reconstruct_positions,
)
from app.analytics.wallet_stats import (
    format_report as format_wallet_stats,
)
from app.analytics.wallet_stats import (
    load_performance as load_wallet_performance,
)
from app.analytics.wallet_table import build_rows, format_tables
from app.config import DEMO_DATABASE_PATH
from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.observation.performance import (
    format_report as format_post_performance,
)
from app.observation.performance import (
    load_performance as load_post_performance,
)
from app.strategy.backtest import (
    BacktestConfig,
    simulate_entries,
)
from app.strategy.backtest import (
    format_report as format_backtest,
)


def demo_wallets(database_path: str) -> tuple[str, ...]:
    """Return the fixture's wallets without consulting environment config."""
    path = Path(database_path)
    if not path.exists():
        raise FileNotFoundError(f"Demo database not found: {database_path}")
    with get_connection(str(path)) as connection:
        rows = connection.execute(
            """
            SELECT wallet FROM trades
            UNION
            SELECT wallet_address FROM entry_snapshots
            """
        ).fetchall()
    return tuple(sorted({row[0] for row in rows if row[0]}))


@contextmanager
def _working_copy(database_path: str) -> Iterator[str]:
    """Copy the fixture so opening it never mutates the tracked database."""
    source = Path(database_path)
    if not source.exists():
        raise FileNotFoundError(f"Demo database not found: {database_path}")
    with tempfile.TemporaryDirectory(prefix="demo-collector-") as directory:
        working = Path(directory) / "demo_collector.db"
        shutil.copyfile(source, working)
        yield str(working)


def _demo_backtest(database_path: str, wallets: tuple[str, ...]):
    repository = TradeRepository(database_path)
    labels = {
        wallet: f"wallet_{index}"
        for index, wallet in enumerate(wallets, start=1)
    }
    entries: list[EntrySnapshot] = []
    observations_by_entry: dict[str, list[ObservationSnapshot]] = defaultdict(list)
    for wallet in wallets:
        entries.extend(repository.get_entry_snapshots(wallet))
        for observation in repository.get_observation_snapshots(wallet=wallet):
            observations_by_entry[observation.entry_snapshot_id].append(observation)
    return simulate_entries(
        entries, dict(observations_by_entry), labels, BacktestConfig()
    )


def _build_demo_report(display_path: str, working_path: str) -> str:
    wallets = demo_wallets(working_path)
    if not wallets:
        raise ValueError(f"No demo wallets found in {display_path}")

    sections: list[str] = [
        "# Demo reports",
        "",
        f"Fixture database: `{display_path}`",
        "All wallets are synthetic and labeled `wallet_1…N`.",
        "",
        "## Wallet table",
        "",
        format_tables(build_rows(working_path, wallets)),
        "",
        "## Wallet performance",
        "",
    ]
    for index, wallet in enumerate(wallets, start=1):
        sections.extend(
            [
                f"### wallet_{index}",
                "",
                format_wallet_stats(
                    load_wallet_performance(working_path, wallet)
                ),
                "",
            ]
        )

    positions = reconstruct_positions(working_path, None)
    sections.extend(
        [
            "## Positions",
            "",
            format_positions(positions, wallets),
            "",
        ]
    )

    intelligence_rows = [
        build_intelligence(working_path, wallet, label=f"wallet_{index}")
        for index, wallet in enumerate(wallets, start=1)
    ]
    sections.extend(
        [
            "## Intelligence",
            "",
            format_reports(intelligence_rows),
            "",
        ]
    )

    sections.extend(
        [
            "## Post-entry performance",
            "",
            format_post_performance(
                load_post_performance(working_path, None)
            ),
            "",
            "## Backtest",
            "",
            format_backtest(_demo_backtest(working_path, wallets)),
            "",
        ]
    )
    return "\n".join(sections).rstrip() + "\n"


def build_demo_report(database_path: str) -> str:
    with _working_copy(database_path) as working_path:
        return _build_demo_report(database_path, working_path)


def write_demo_reports(database_path: str, output_dir: str) -> list[Path]:
    combined = build_demo_report(database_path)
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "all_reports.md"
    output.write_text(combined)
    return [output]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run all reports against the sanitized demo database."
    )
    parser.add_argument(
        "--database",
        default=DEMO_DATABASE_PATH,
        help="Demo SQLite database (default: configured DEMO_DATABASE_PATH).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Write all_reports.md to this directory instead of printing.",
    )
    args = parser.parse_args(argv)

    if args.output_dir:
        for path in write_demo_reports(args.database, args.output_dir):
            print(path)
        return 0
    print(build_demo_report(args.database), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
