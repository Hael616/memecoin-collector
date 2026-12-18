"""Post-entry performance from stored entry and observation snapshots.

The collector already records what the token did after each buy. This module
turns those checkpoints into returns against the wallet's all-in entry basis,
plus path statistics: best/worst excursion, time to peak, and drawdown.

Returns are measured from `token_price_sol_at_entry_gross` (the wallet's
all-in fill) when available, so they answer "what did this entry return?"
rather than "how did the curve move?". The post-trade spot is kept alongside
so market movement and fee drag can be separated.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Iterable, Sequence

from app.config import (
    DATABASE_PATH,
    OBSERVATION_INTERVALS,
    WALLET_ADDRESS,
    WALLET_ADDRESSES,
)
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade

ZERO = Decimal("0")
HUNDRED = Decimal("100")
_DEFAULT_WALLET = WALLET_ADDRESS if len(WALLET_ADDRESSES) <= 1 else None


def _decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, ZERO) / Decimal(len(values))


def _median(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def entry_basis_price(entry: EntrySnapshot) -> Decimal | None:
    """All-in SOL price per token paid at entry."""
    gross_price = _decimal(entry.token_price_sol_at_entry_gross)
    if gross_price is not None and gross_price > 0:
        return gross_price
    curve_price = _decimal(entry.token_price_sol_at_entry)
    if curve_price is not None and curve_price > 0:
        return curve_price
    tokens = _decimal(entry.token_amount)
    gross_sol = _decimal(entry.gross_sol_spent)
    if gross_sol is None:
        gross_sol = _decimal(entry.sol_spent) or ZERO
        gross_sol += _decimal(entry.fee_sol) or ZERO
    if tokens is not None and tokens > 0 and gross_sol > 0:
        return gross_sol / tokens
    return None


@dataclass(frozen=True)
class Checkpoint:
    elapsed_seconds: int
    price_sol: Decimal
    return_pct: Decimal
    return_vs_spot_pct: Decimal | None
    late_seconds: Decimal | None


@dataclass(frozen=True)
class EntryPerformance:
    signature: str
    entry_key: str
    wallet: str
    mint: str
    program: str
    entry_price_sol: Decimal | None
    entry_spot_sol: Decimal | None
    gross_sol_spent: Decimal
    token_amount: Decimal
    checkpoints: tuple[Checkpoint, ...]
    observed_checkpoints: int
    last_observed_elapsed: int | None
    expected_checkpoints: int
    window_started: bool
    window_seconds: int | None = None
    exit_elapsed_seconds: int | None = None
    expected_intervals: tuple[int, ...] = ()

    @property
    def exited_before_window(self) -> bool:
        if self.exit_elapsed_seconds is None or self.window_seconds is None:
            return False
        return self.exit_elapsed_seconds < self.window_seconds

    @property
    def is_priced(self) -> bool:
        return self.entry_price_sol is not None and bool(self.checkpoints)

    @property
    def priced_checkpoints(self) -> int:
        return len(self.checkpoints)

    @property
    def coverage_pct(self) -> Decimal | None:
        if not self.window_started or self.expected_checkpoints <= 0:
            return None
        covered = min(self.observed_checkpoints, self.expected_checkpoints)
        return Decimal(covered) / Decimal(self.expected_checkpoints) * HUNDRED

    @property
    def window_complete(self) -> bool:
        return (
            self.window_started
            and self.expected_checkpoints > 0
            and self.observed_checkpoints >= self.expected_checkpoints
        )

    @property
    def final_return_pct(self) -> Decimal | None:
        return self.checkpoints[-1].return_pct if self.checkpoints else None

    @property
    def max_return_pct(self) -> Decimal | None:
        if not self.checkpoints:
            return None
        return max(point.return_pct for point in self.checkpoints)

    @property
    def min_return_pct(self) -> Decimal | None:
        if not self.checkpoints:
            return None
        return min(point.return_pct for point in self.checkpoints)

    @property
    def time_to_peak_seconds(self) -> int | None:
        if not self.checkpoints:
            return None
        peak = max(self.checkpoints, key=lambda point: point.return_pct)
        return peak.elapsed_seconds

    @property
    def max_drawdown_pct(self) -> Decimal | None:
        """Worst decline from a previously observed peak, in percentage points."""
        if not self.checkpoints:
            return None
        peak: Decimal | None = None
        drawdown = ZERO
        for point in self.checkpoints:
            if peak is None or point.return_pct > peak:
                peak = point.return_pct
            decline = point.return_pct - peak
            if decline < drawdown:
                drawdown = decline
        return drawdown

    @property
    def is_win(self) -> bool:
        final = self.final_return_pct
        return final is not None and final > 0


def build_entry_performance(
    entry: EntrySnapshot,
    observations: Iterable[ObservationSnapshot],
    *,
    expected_intervals: Sequence[int],
    program: str = "unknown",
    window_started: bool = True,
    exit_elapsed_seconds: int | None = None,
) -> EntryPerformance:
    basis = entry_basis_price(entry)
    spot = _decimal(entry.token_price_sol_at_entry)

    ordered = sorted(observations, key=lambda item: item.elapsed_seconds)
    checkpoints: list[Checkpoint] = []
    for observation in ordered:
        price = _decimal(observation.price_sol)
        if price is None or price <= 0 or basis is None:
            continue
        return_pct = (price / basis - 1) * HUNDRED
        return_vs_spot = (
            (price / spot - 1) * HUNDRED
            if spot is not None and spot > 0
            else None
        )
        late_seconds = None
        if observation.target_at is not None and observation.observed_at is not None:
            late_seconds = Decimal(
                str(
                    round(
                        (
                            observation.observed_at - observation.target_at
                        ).total_seconds(),
                        3,
                    )
                )
            )
        checkpoints.append(
            Checkpoint(
                elapsed_seconds=observation.elapsed_seconds,
                price_sol=price,
                return_pct=return_pct,
                return_vs_spot_pct=return_vs_spot,
                late_seconds=late_seconds,
            )
        )

    last_observed = ordered[-1].elapsed_seconds if ordered else None
    return EntryPerformance(
        signature=entry.transaction_signature,
        entry_key=entry.entry_key,
        wallet=entry.wallet_address,
        mint=entry.token_mint,
        program=program,
        entry_price_sol=basis,
        entry_spot_sol=spot,
        gross_sol_spent=_decimal(entry.gross_sol_spent) or ZERO,
        token_amount=_decimal(entry.token_amount) or ZERO,
        checkpoints=tuple(checkpoints),
        observed_checkpoints=len(ordered),
        last_observed_elapsed=last_observed,
        expected_checkpoints=len(expected_intervals),
        window_started=window_started,
        window_seconds=(
            max(expected_intervals) if expected_intervals else None
        ),
        exit_elapsed_seconds=exit_elapsed_seconds,
        expected_intervals=tuple(expected_intervals),
    )


@dataclass(frozen=True)
class HorizonStats:
    elapsed_seconds: int
    count: int
    mean_return_pct: Decimal
    median_return_pct: Decimal


@dataclass(frozen=True)
class CohortStats:
    entries: int
    priced: int
    mean_final_return_pct: Decimal | None
    median_final_return_pct: Decimal | None
    mean_max_return_pct: Decimal | None
    mean_min_return_pct: Decimal | None
    win_rate_pct: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "entries": self.entries,
            "priced": self.priced,
            "final_return_pct": {
                "mean": _str(self.mean_final_return_pct),
                "median": _str(self.median_final_return_pct),
            },
            "max_return_pct": _str(self.mean_max_return_pct),
            "min_return_pct": _str(self.mean_min_return_pct),
            "win_rate_pct": _str(self.win_rate_pct),
        }


def _cohort(entries: Sequence[EntryPerformance]) -> CohortStats:
    priced = [entry for entry in entries if entry.is_priced]
    finals = [
        entry.final_return_pct
        for entry in priced
        if entry.final_return_pct is not None
    ]
    maxes = [
        entry.max_return_pct
        for entry in priced
        if entry.max_return_pct is not None
    ]
    mins = [
        entry.min_return_pct
        for entry in priced
        if entry.min_return_pct is not None
    ]
    wins = sum(1 for entry in priced if entry.is_win)
    return CohortStats(
        entries=len(entries),
        priced=len(priced),
        mean_final_return_pct=_mean(finals),
        median_final_return_pct=_median(finals),
        mean_max_return_pct=_mean(maxes),
        mean_min_return_pct=_mean(mins),
        win_rate_pct=(
            Decimal(wins) / Decimal(len(priced)) * HUNDRED
            if priced
            else None
        ),
    )


@dataclass(frozen=True)
class PerformanceReport:
    entries: tuple[EntryPerformance, ...]

    @property
    def priced_entries(self) -> tuple[EntryPerformance, ...]:
        return tuple(entry for entry in self.entries if entry.is_priced)

    @property
    def unpriced_entries(self) -> tuple[EntryPerformance, ...]:
        return tuple(
            entry
            for entry in self.entries
            if entry.observed_checkpoints > 0 and not entry.is_priced
        )

    @property
    def no_checkpoint_entries(self) -> tuple[EntryPerformance, ...]:
        return tuple(
            entry for entry in self.entries if entry.observed_checkpoints == 0
        )

    @property
    def complete_entries(self) -> tuple[EntryPerformance, ...]:
        return tuple(entry for entry in self.entries if entry.window_complete)

    @property
    def truncated_entries(self) -> tuple[EntryPerformance, ...]:
        return tuple(
            entry
            for entry in self.entries
            if entry.window_started and not entry.window_complete
        )

    @property
    def exited_count(self) -> int:
        return sum(1 for entry in self.entries if entry.exited_before_window)

    @property
    def complete_stats(self) -> CohortStats:
        return _cohort(self.complete_entries)

    @property
    def truncated_stats(self) -> CohortStats:
        return _cohort(self.truncated_entries)

    @property
    def mint_count(self) -> int:
        return len({entry.mint for entry in self.entries})

    @property
    def final_returns(self) -> list[Decimal]:
        return [
            entry.final_return_pct
            for entry in self.priced_entries
            if entry.final_return_pct is not None
        ]

    @property
    def mean_final_return_pct(self) -> Decimal | None:
        return _mean(self.final_returns)

    @property
    def median_final_return_pct(self) -> Decimal | None:
        return _median(self.final_returns)

    @property
    def mean_max_return_pct(self) -> Decimal | None:
        return _mean(
            [
                entry.max_return_pct
                for entry in self.priced_entries
                if entry.max_return_pct is not None
            ]
        )

    @property
    def median_max_return_pct(self) -> Decimal | None:
        return _median(
            [
                entry.max_return_pct
                for entry in self.priced_entries
                if entry.max_return_pct is not None
            ]
        )

    @property
    def mean_min_return_pct(self) -> Decimal | None:
        return _mean(
            [
                entry.min_return_pct
                for entry in self.priced_entries
                if entry.min_return_pct is not None
            ]
        )

    @property
    def median_min_return_pct(self) -> Decimal | None:
        return _median(
            [
                entry.min_return_pct
                for entry in self.priced_entries
                if entry.min_return_pct is not None
            ]
        )

    @property
    def win_rate_pct(self) -> Decimal | None:
        if not self.priced_entries:
            return None
        wins = sum(1 for entry in self.priced_entries if entry.is_win)
        return Decimal(wins) / Decimal(len(self.priced_entries)) * HUNDRED

    @property
    def reached_positive_pct(self) -> Decimal | None:
        if not self.priced_entries:
            return None
        positive = sum(
            1
            for entry in self.priced_entries
            if entry.max_return_pct is not None and entry.max_return_pct > 0
        )
        return Decimal(positive) / Decimal(len(self.priced_entries)) * HUNDRED

    @property
    def horizons(self) -> tuple[HorizonStats, ...]:
        grouped: dict[int, list[Decimal]] = defaultdict(list)
        for entry in self.entries:
            for point in entry.checkpoints:
                grouped[point.elapsed_seconds].append(point.return_pct)
        stats: list[HorizonStats] = []
        for elapsed in sorted(grouped):
            returns = grouped[elapsed]
            stats.append(
                HorizonStats(
                    elapsed_seconds=elapsed,
                    count=len(returns),
                    mean_return_pct=_mean(returns) or ZERO,
                    median_return_pct=_median(returns) or ZERO,
                )
            )
        return tuple(stats)

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "entries": len(self.entries),
            "mints": self.mint_count,
            "priced_entries": len(self.priced_entries),
            "unpriced_entries": len(self.unpriced_entries),
            "no_checkpoint_entries": len(self.no_checkpoint_entries),
            "complete_windows": len(self.complete_entries),
            "exited_before_window": self.exited_count,
            "cohorts": {
                "complete": self.complete_stats.to_dict(),
                "truncated": self.truncated_stats.to_dict(),
            },
            "final_return_pct": {
                "mean": _str(self.mean_final_return_pct),
                "median": _str(self.median_final_return_pct),
            },
            "max_return_pct": {
                "mean": _str(self.mean_max_return_pct),
                "median": _str(self.median_max_return_pct),
            },
            "min_return_pct": {
                "mean": _str(self.mean_min_return_pct),
                "median": _str(self.median_min_return_pct),
            },
            "win_rate_pct": _str(self.win_rate_pct),
            "reached_positive_pct": _str(self.reached_positive_pct),
            "horizons": [
                {
                    "elapsed_seconds": horizon.elapsed_seconds,
                    "count": horizon.count,
                    "mean_return_pct": str(horizon.mean_return_pct),
                    "median_return_pct": str(horizon.median_return_pct),
                }
                for horizon in self.horizons
            ],
            "per_entry": [
                {
                    "signature": entry.signature,
                    "mint": entry.mint,
                    "program": entry.program,
                    "priced": entry.is_priced,
                    "entry_price_sol": _str(entry.entry_price_sol),
                    "entry_spot_sol": _str(entry.entry_spot_sol),
                    "final_return_pct": _str(entry.final_return_pct),
                    "max_return_pct": _str(entry.max_return_pct),
                    "min_return_pct": _str(entry.min_return_pct),
                    "time_to_peak_seconds": entry.time_to_peak_seconds,
                    "max_drawdown_pct": _str(entry.max_drawdown_pct),
                    "observed_checkpoints": entry.observed_checkpoints,
                    "priced_checkpoints": entry.priced_checkpoints,
                    "expected_checkpoints": entry.expected_checkpoints,
                    "expected_intervals": list(entry.expected_intervals),
                    "coverage_pct": _str(entry.coverage_pct),
                    "window_complete": entry.window_complete,
                    "window_started": entry.window_started,
                    "no_checkpoints": entry.observed_checkpoints == 0,
                    "window_seconds": entry.window_seconds,
                    "exit_elapsed_seconds": entry.exit_elapsed_seconds,
                    "exited_before_window": entry.exited_before_window,
                    "checkpoints": [
                        {
                            "elapsed_seconds": point.elapsed_seconds,
                            "price_sol": str(point.price_sol),
                            "return_pct": str(point.return_pct),
                            "return_vs_spot_pct": _str(point.return_vs_spot_pct),
                            "late_seconds": _str(point.late_seconds),
                        }
                        for point in entry.checkpoints
                    ],
                }
                for entry in self.entries
            ],
        }


def _expected_intervals(
    entry_key: str,
    durations: dict[str, int],
    explicit: Sequence[int] | None,
    planned: dict[str, tuple[int, ...]] | None = None,
) -> tuple[int, ...]:
    if explicit is not None:
        return tuple(explicit)
    if planned:
        stored = planned.get(entry_key)
        if stored:
            return tuple(stored)
    duration = durations.get(entry_key)
    if duration is not None and duration > 0:
        configured = tuple(
            interval for interval in OBSERVATION_INTERVALS if interval <= duration
        )
        return configured or (duration,)
    return tuple(OBSERVATION_INTERVALS)


def summarize_entries(
    entries: Iterable[EntrySnapshot],
    observations_by_entry: dict[str, list[ObservationSnapshot]],
    *,
    programs: dict[str, str] | None = None,
    durations: dict[str, int] | None = None,
    planned_intervals: dict[str, tuple[int, ...]] | None = None,
    exits: dict[str, int] | None = None,
    intervals: Sequence[int] | None = None,
) -> PerformanceReport:
    programs = programs or {}
    durations = durations or {}
    planned_intervals = planned_intervals or {}
    exits = exits or {}
    performances: list[EntryPerformance] = []
    for entry in entries:
        entry_key = entry.entry_key
        observations = observations_by_entry.get(entry_key, [])
        window_started = entry_key in durations or bool(observations)
        performances.append(
            build_entry_performance(
                entry,
                observations,
                expected_intervals=(
                    _expected_intervals(
                        entry_key,
                        durations,
                        intervals,
                        planned_intervals,
                    )
                    if window_started
                    else ()
                ),
                program=programs.get(entry.transaction_signature, "unknown"),
                window_started=window_started,
                exit_elapsed_seconds=exits.get(entry_key),
            )
        )
    return PerformanceReport(entries=tuple(performances))


def _exit_elapsed_by_entry(
    entries: Iterable[EntrySnapshot], trades: Iterable[Trade]
) -> dict[str, int]:
    """Elapsed seconds from each entry to the first later sell of that mint."""
    sells: dict[str, list[int]] = defaultdict(list)
    for trade in trades:
        if (
            getattr(trade, "side", None) == "sell"
            and getattr(trade, "timestamp", None) is not None
        ):
            sells[trade.mint].append(int(trade.timestamp))
    for timestamps in sells.values():
        timestamps.sort()

    exits: dict[str, int] = {}
    for entry in entries:
        if entry.transaction_time is None:
            continue
        entry_timestamp = int(entry.transaction_time.timestamp())
        for timestamp in sells.get(entry.token_mint, []):
            if timestamp >= entry_timestamp:
                exits[entry.entry_key] = max(
                    0, timestamp - entry_timestamp
                )
                break
    return exits


def load_performance(
    database_path: str,
    wallet: str | None = None,
    *,
    intervals: Sequence[int] | None = None,
    read_only: bool = False,
) -> PerformanceReport:
    repository = TradeRepository(database_path, read_only=read_only)
    entries = repository.get_entry_snapshots(wallet)
    observations = repository.get_observation_snapshots(wallet=wallet)
    trades = repository.get_trades(wallet)
    programs = {trade.signature: trade.program for trade in trades}
    durations = repository.get_observation_durations(wallet)
    planned_intervals = repository.get_observation_intervals(wallet)
    exits = _exit_elapsed_by_entry(entries, trades)

    by_entry: dict[str, list[ObservationSnapshot]] = defaultdict(list)
    for observation in observations:
        by_entry[observation.entry_snapshot_id].append(observation)

    return summarize_entries(
        entries,
        by_entry,
        programs=programs,
        durations=durations,
        planned_intervals=planned_intervals,
        exits=exits,
        intervals=intervals,
    )


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _format_rate(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}%"


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def _format_price(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.6g}"


def _format_drawdown(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}%"


def _format_seconds(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}s"


def format_report(report: PerformanceReport) -> str:
    lines: list[str] = []
    lines.append(
        f"Post-entry performance: {len(report.entries)} "
        f"{_plural(len(report.entries), 'entry', 'entries')} across "
        f"{report.mint_count} {_plural(report.mint_count, 'mint', 'mints')}"
    )
    lines.append(
        f"  priced: {len(report.priced_entries)} "
        f"(complete windows: {len(report.complete_entries)}) / "
        f"unpriced: {len(report.unpriced_entries)} / "
        f"no checkpoints: {len(report.no_checkpoint_entries)}"
    )
    lines.append(
        "  final return: "
        f"mean {_format_pct(report.mean_final_return_pct)} "
        f"median {_format_pct(report.median_final_return_pct)}"
    )
    lines.append(
        "  max return (MFE): "
        f"mean {_format_pct(report.mean_max_return_pct)} "
        f"median {_format_pct(report.median_max_return_pct)}"
    )
    lines.append(
        "  min return (MAE): "
        f"mean {_format_pct(report.mean_min_return_pct)} "
        f"median {_format_pct(report.median_min_return_pct)}"
    )
    lines.append(
        f"  win rate (final > 0): {_format_rate(report.win_rate_pct)}  "
        f"reached positive: {_format_rate(report.reached_positive_pct)}"
    )

    if report.entries:
        lines.append("  cohorts:")
        for label, stats in (
            ("complete", report.complete_stats),
            ("truncated", report.truncated_stats),
        ):
            lines.append(
                f"    {label}: n={stats.entries} priced={stats.priced} "
                f"final mean={_format_pct(stats.mean_final_return_pct)} "
                f"median={_format_pct(stats.median_final_return_pct)} "
                f"win={_format_rate(stats.win_rate_pct)}"
            )
        lines.append(
            f"    exited before window end: {report.exited_count}"
        )

    if report.horizons:
        lines.append("  by horizon:")
        for horizon in report.horizons:
            lines.append(
                f"    T+{horizon.elapsed_seconds}s n={horizon.count} "
                f"mean={_format_pct(horizon.mean_return_pct)} "
                f"median={_format_pct(horizon.median_return_pct)}"
            )

    if report.entries:
        lines.append("")
        lines.append("Per entry:")
        for entry in report.entries:
            lines.append(
                f"  {entry.signature[:8]} {entry.mint[:8]} {entry.program}"
            )
            peak = entry.time_to_peak_seconds
            peak_label = f"{peak}s" if peak is not None else "n/a"
            lines.append(
                f"    basis={_format_price(entry.entry_price_sol)} "
                f"spot={_format_price(entry.entry_spot_sol)} "
                f"final={_format_pct(entry.final_return_pct)} "
                f"mfe={_format_pct(entry.max_return_pct)} "
                f"mae={_format_pct(entry.min_return_pct)} "
                f"peak@{peak_label} "
                f"dd={_format_drawdown(entry.max_drawdown_pct)}"
            )
            if entry.exit_elapsed_seconds is not None:
                exit_label = f"T+{entry.exit_elapsed_seconds}s"
                if entry.exited_before_window:
                    exit_label += " (before window end)"
                lines.append(f"    exit={exit_label}")
            if not entry.window_started:
                lines.append(
                    "    no observation window (entry was not observed)"
                )
                continue
            if entry.observed_checkpoints == 0:
                lines.append(
                    "    no checkpoints captured "
                    "(position closed before the first interval)"
                )
                continue
            lines.append(
                f"    checkpoints={entry.observed_checkpoints}/"
                f"{entry.expected_checkpoints} "
                f"coverage={_format_rate(entry.coverage_pct)} "
                f"complete={entry.window_complete}"
            )
            if not entry.is_priced:
                lines.append("    unpriced (no SOL checkpoint price)")
                continue
            for point in entry.checkpoints:
                spot_label = (
                    f" (vs spot {_format_pct(point.return_vs_spot_pct)})"
                    if point.return_vs_spot_pct is not None
                    else ""
                )
                lines.append(
                    f"    T+{point.elapsed_seconds}s "
                    f"{_format_pct(point.return_pct)}{spot_label} "
                    f"late={_format_seconds(point.late_seconds)}"
                )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report post-entry token performance from observations."
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Path to the SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--wallet",
        default=_DEFAULT_WALLET,
        help=(
            "Wallet to report; defaults to the configured wallet, or all "
            "configured wallets when several are configured."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of a text report.",
    )
    args = parser.parse_args(argv)

    report = load_performance(args.database, args.wallet)
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
