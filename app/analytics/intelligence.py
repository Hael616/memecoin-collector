"""Wallet intelligence aggregates for Phase 9.

The one-question reports already answer "what did this trade do?". This module
adds the behavioral view: return consistency, entry-to-detection latency,
preferred entry market-cap/liquidity ranges, and graduation behavior. It reads
only stored research data and never queries the chain or an external API.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.analytics.positions import Position, reconstruct_positions
from app.analytics.wallet_stats import (
    load_performance as load_wallet_performance,
)
from app.config import DATABASE_PATH, WALLET_ADDRESS, WALLET_ADDRESSES
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.observation.performance import (
    EntryPerformance,
)
from app.observation.performance import (
    load_performance as load_post_performance,
)

ZERO = Decimal("0")
HUNDRED = Decimal("100")
_DEFAULT_WALLET = WALLET_ADDRESS if len(WALLET_ADDRESSES) <= 1 else None

LATENCY_METRICS: tuple[tuple[str, str], ...] = (
    ("block_to_wss_ms", "block -> WSS"),
    ("wss_to_rpc_ms", "WSS -> RPC"),
    ("rpc_to_parser_ms", "RPC -> parser"),
    ("retrieval_ms", "retrieval"),
    ("retrieval_to_parser_ms", "retrieval -> parser"),
    ("parser_to_detection_ms", "parser -> detection"),
    ("signature_to_retrieval_ms", "signature -> retrieval"),
)

MARKET_CAP_BUCKETS: tuple[tuple[str, Decimal, Decimal | None], ...] = (
    ("<10 SOL", ZERO, Decimal("10")),
    ("10-25 SOL", Decimal("10"), Decimal("25")),
    ("25-50 SOL", Decimal("25"), Decimal("50")),
    ("50-100 SOL", Decimal("50"), Decimal("100")),
    ("100-250 SOL", Decimal("100"), Decimal("250")),
    (">=250 SOL", Decimal("250"), None),
)

LIQUIDITY_BUCKETS: tuple[tuple[str, Decimal, Decimal | None], ...] = (
    ("<2 SOL", ZERO, Decimal("2")),
    ("2-5 SOL", Decimal("2"), Decimal("5")),
    ("5-10 SOL", Decimal("5"), Decimal("10")),
    ("10-25 SOL", Decimal("10"), Decimal("25")),
    (">=25 SOL", Decimal("25"), None),
)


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


def _percentile(values: Sequence[Decimal], percentile: Decimal) -> Decimal | None:
    """Linear-interpolated percentile over already-collected values."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = Decimal(len(ordered) - 1) * percentile / HUNDRED
    lower_index = int(rank)
    upper_index = min(lower_index + 1, len(ordered) - 1)
    fraction = rank - Decimal(lower_index)
    return ordered[lower_index] + (
        ordered[upper_index] - ordered[lower_index]
    ) * fraction


def _stddev(values: Sequence[Decimal]) -> Decimal | None:
    if len(values) < 2:
        return None
    mean = sum(values, ZERO) / Decimal(len(values))
    variance = sum(((value - mean) ** 2 for value in values), ZERO) / Decimal(
        len(values)
    )
    return variance.sqrt()


def _rate(numerator: int, denominator: int) -> Decimal | None:
    if denominator <= 0:
        return None
    return Decimal(numerator) / Decimal(denominator) * HUNDRED


@dataclass(frozen=True)
class LatencyStats:
    metric: str
    label: str
    count: int
    mean_ms: Decimal
    median_ms: Decimal
    p90_ms: Decimal
    max_ms: Decimal

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "label": self.label,
            "count": self.count,
            "mean_ms": str(self.mean_ms),
            "median_ms": str(self.median_ms),
            "p90_ms": str(self.p90_ms),
            "max_ms": str(self.max_ms),
        }


@dataclass(frozen=True)
class RangeBucket:
    label: str
    entries: int
    priced: int
    mean_final_return_pct: Decimal | None
    win_rate_pct: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "entries": self.entries,
            "priced": self.priced,
            "mean_final_return_pct": _str(self.mean_final_return_pct),
            "win_rate_pct": _str(self.win_rate_pct),
        }


@dataclass(frozen=True)
class CohortOutcome:
    entries: int
    priced: int
    mean_final_return_pct: Decimal | None
    mean_max_return_pct: Decimal | None
    win_rate_pct: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "priced": self.priced,
            "mean_final_return_pct": _str(self.mean_final_return_pct),
            "mean_max_return_pct": _str(self.mean_max_return_pct),
            "win_rate_pct": _str(self.win_rate_pct),
        }


@dataclass(frozen=True)
class GraduationStats:
    graduated: CohortOutcome
    not_graduated: CohortOutcome
    unknown_entries: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "graduated": self.graduated.to_dict(),
            "not_graduated": self.not_graduated.to_dict(),
            "unknown_entries": self.unknown_entries,
        }


@dataclass(frozen=True)
class WalletIntelligence:
    label: str
    trades: int
    buys: int
    sells: int
    backfilled_trades: int
    active_span_hours: Decimal | None
    trades_per_day: Decimal | None
    round_trips: int
    multi_venue_round_trips: int
    curve_to_pool_round_trips: int
    win_rate_pct: Decimal | None
    profit_factor: Decimal | None
    mean_return_pct: Decimal | None
    median_return_pct: Decimal | None
    return_std_pct: Decimal | None
    return_cv_pct: Decimal | None
    best_return_pct: Decimal | None
    worst_return_pct: Decimal | None
    max_consecutive_losses: int
    mean_multiple: Decimal | None
    median_multiple: Decimal | None
    mean_max_multiple: Decimal | None
    median_max_multiple: Decimal | None
    mean_holding_seconds: Decimal | None
    median_holding_seconds: Decimal | None
    mean_time_to_peak_seconds: Decimal | None
    median_time_to_peak_seconds: Decimal | None
    entries: int
    priced_entries: int
    skipped_observations: int
    latency: tuple[LatencyStats, ...]
    market_cap_ranges: tuple[RangeBucket, ...]
    liquidity_ranges: tuple[RangeBucket, ...]
    graduation: GraduationStats

    def to_dict(self) -> dict[str, Any]:
        return {
            "wallet": self.label,
            "trades": self.trades,
            "buys": self.buys,
            "sells": self.sells,
            "backfilled_trades": self.backfilled_trades,
            "active_span_hours": _str(self.active_span_hours),
            "trades_per_day": _str(self.trades_per_day),
            "round_trips": self.round_trips,
            "multi_venue_round_trips": self.multi_venue_round_trips,
            "curve_to_pool_round_trips": self.curve_to_pool_round_trips,
            "win_rate_pct": _str(self.win_rate_pct),
            "profit_factor": _str(self.profit_factor),
            "return_pct": {
                "mean": _str(self.mean_return_pct),
                "median": _str(self.median_return_pct),
                "std": _str(self.return_std_pct),
                "cv": _str(self.return_cv_pct),
                "best": _str(self.best_return_pct),
                "worst": _str(self.worst_return_pct),
                "max_consecutive_losses": self.max_consecutive_losses,
            },
            "multiple": {
                "mean": _str(self.mean_multiple),
                "median": _str(self.median_multiple),
                "mean_max": _str(self.mean_max_multiple),
                "median_max": _str(self.median_max_multiple),
            },
            "holding_seconds": {
                "mean": _str(self.mean_holding_seconds),
                "median": _str(self.median_holding_seconds),
            },
            "time_to_peak_seconds": {
                "mean": _str(self.mean_time_to_peak_seconds),
                "median": _str(self.median_time_to_peak_seconds),
            },
            "entries": self.entries,
            "priced_entries": self.priced_entries,
            "skipped_observations": self.skipped_observations,
            "latency": [item.to_dict() for item in self.latency],
            "market_cap_ranges": [
                item.to_dict() for item in self.market_cap_ranges
            ],
            "liquidity_ranges": [
                item.to_dict() for item in self.liquidity_ranges
            ],
            "graduation": self.graduation.to_dict(),
        }


def _str(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _latency_stats(
    trades: Sequence[Trade], entries: Sequence[EntrySnapshot]
) -> tuple[LatencyStats, ...]:
    # Backfilled signatures were received from a poller, not from a live WSS
    # notification, so block/WSS timings would measure the backfill delay.
    live_trades = [
        trade
        for trade in trades
        if (trade.latency_ms or {}).get("ingest_mode") != "backfill"
    ]
    live_pairs = {(trade.signature, trade.wallet) for trade in live_trades}
    stats: list[LatencyStats] = []
    for metric, label in LATENCY_METRICS:
        values: list[Decimal] = []
        for trade in live_trades:
            raw = trade.latency_ms.get(metric) if trade.latency_ms else None
            if isinstance(raw, bool) or not isinstance(
                raw, (int, float, Decimal)
            ):
                continue
            values.append(Decimal(str(raw)))
        if values:
            stats.append(_stats_for(metric, label, values))

    detection_values = [
        Decimal(str(entry.detection_latency_ms))
        for entry in entries
        if entry.detection_latency_ms is not None
        and (entry.transaction_signature, entry.wallet_address) in live_pairs
    ]
    if detection_values:
        stats.append(
            _stats_for(
                "detection_latency_ms",
                "transaction -> snapshot",
                detection_values,
            )
        )
    return tuple(stats)


def _stats_for(
    metric: str, label: str, values: Sequence[Decimal]
) -> LatencyStats:
    return LatencyStats(
        metric=metric,
        label=label,
        count=len(values),
        mean_ms=_mean(values) or ZERO,
        median_ms=_median(values) or ZERO,
        p90_ms=_percentile(values, Decimal("90")) or ZERO,
        max_ms=max(values),
    )


def _range_buckets(
    pairs: Sequence[tuple[Decimal, Decimal | None]],
    buckets: Sequence[tuple[str, Decimal, Decimal | None]],
) -> tuple[RangeBucket, ...]:
    results: list[RangeBucket] = []
    for label, lower, upper in buckets:
        selected = [
            final
            for value, final in pairs
            if value >= lower and (upper is None or value < upper)
        ]
        priced = [final for final in selected if final is not None]
        wins = sum(1 for final in priced if final > 0)
        results.append(
            RangeBucket(
                label=label,
                entries=len(selected),
                priced=len(priced),
                mean_final_return_pct=_mean(priced),
                win_rate_pct=_rate(wins, len(priced)),
            )
        )
    return tuple(results)


def _cohort(
    entries: Sequence[EntrySnapshot],
    by_entry: dict[str, EntryPerformance],
) -> CohortOutcome:
    priced = [
        by_entry[entry.entry_key]
        for entry in entries
        if entry.entry_key in by_entry
        and by_entry[entry.entry_key].is_priced
    ]
    finals = [
        performance.final_return_pct
        for performance in priced
        if performance.final_return_pct is not None
    ]
    maxes = [
        performance.max_return_pct
        for performance in priced
        if performance.max_return_pct is not None
    ]
    wins = sum(1 for value in finals if value > 0)
    return CohortOutcome(
        entries=len(entries),
        priced=len(priced),
        mean_final_return_pct=_mean(finals),
        mean_max_return_pct=_mean(maxes),
        win_rate_pct=_rate(wins, len(finals)),
    )


def _graduation_stats(
    entries: Sequence[EntrySnapshot],
    observations: Sequence[ObservationSnapshot],
    by_entry: dict[str, EntryPerformance],
) -> GraduationStats:
    latest: dict[str, ObservationSnapshot] = {}
    for observation in observations:
        current = latest.get(observation.entry_snapshot_id)
        if current is None or observation.elapsed_seconds > current.elapsed_seconds:
            latest[observation.entry_snapshot_id] = observation

    graduated: list[EntrySnapshot] = []
    not_graduated: list[EntrySnapshot] = []
    unknown = 0
    for entry in entries:
        observation = latest.get(entry.entry_key)
        if observation is None or observation.bonding_curve_complete is None:
            unknown += 1
        elif observation.bonding_curve_complete:
            graduated.append(entry)
        else:
            not_graduated.append(entry)

    return GraduationStats(
        graduated=_cohort(graduated, by_entry),
        not_graduated=_cohort(not_graduated, by_entry),
        unknown_entries=unknown,
    )


def _max_consecutive_losses(positions: Sequence[Position]) -> int:
    closed = [
        position
        for position in positions
        if position.status in {"closed", "partial"}
        and position.entry_time is not None
    ]
    closed.sort(key=lambda position: position.entry_time)
    longest = 0
    current = 0
    for position in closed:
        if position.realized_pnl_sol <= ZERO:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def build_intelligence(
    database_path: str,
    wallet: str,
    *,
    label: str = "wallet_1",
    read_only: bool = False,
) -> WalletIntelligence:
    repository = TradeRepository(database_path, read_only=read_only)
    trades = repository.get_trades(wallet)
    entries = repository.get_entry_snapshots(wallet)
    observations = repository.get_observation_snapshots(wallet=wallet)
    status_counts = repository.get_observation_status_counts(wallet)

    wallet_performance = load_wallet_performance(
        database_path, wallet, read_only=read_only
    )
    post = load_post_performance(database_path, wallet, read_only=read_only)
    positions = reconstruct_positions(
        database_path, wallet, read_only=read_only
    ).positions

    round_trips = wallet_performance.round_trips
    returns = [
        mint.realized_pnl_pct
        for mint in round_trips
        if mint.realized_pnl_pct is not None
    ]
    wins = sum(1 for value in returns if value > 0)
    gross_win = sum(
        (mint.realized_pnl_sol for mint in round_trips if mint.realized_pnl_sol > 0),
        ZERO,
    )
    gross_loss = abs(
        sum(
            (
                mint.realized_pnl_sol
                for mint in round_trips
                if mint.realized_pnl_sol < 0
            ),
            ZERO,
        )
    )

    multiples = [
        mint.proceeds_sol / mint.cost_basis_sol
        for mint in round_trips
        if mint.cost_basis_sol > ZERO
    ]
    max_multiples = [
        position.max_multiple
        for position in positions
        if position.max_multiple is not None
    ]
    holding_seconds = [
        Decimal(position.holding_seconds)
        for position in positions
        if position.holding_seconds is not None
        and position.status in {"closed", "partial"}
    ]
    time_to_peak = [
        Decimal(position.time_to_peak_seconds)
        for position in positions
        if position.time_to_peak_seconds is not None
    ]

    timestamps = [
        trade.timestamp for trade in trades if trade.timestamp is not None
    ]
    span_hours = None
    trades_per_day = None
    if len(timestamps) >= 2:
        span_seconds = Decimal(max(timestamps) - min(timestamps))
        span_hours = span_seconds / Decimal(3600)
        if span_hours > ZERO:
            trades_per_day = Decimal(len(trades)) / (span_hours / Decimal(24))

    by_entry = {entry.entry_key: entry for entry in post.entries}
    market_cap_pairs: list[tuple[Decimal, Decimal | None]] = []
    liquidity_pairs: list[tuple[Decimal, Decimal | None]] = []
    for entry in entries:
        performance = by_entry.get(entry.entry_key)
        final = performance.final_return_pct if performance is not None else None
        market_cap = _decimal(entry.market_cap_sol_at_entry)
        if market_cap is not None:
            market_cap_pairs.append((market_cap, final))
        liquidity = _decimal(entry.liquidity_sol_at_entry)
        if liquidity is not None:
            liquidity_pairs.append((liquidity, final))

    return_std = _stddev(returns)
    mean_return = _mean(returns)
    return_cv = None
    if return_std is not None and mean_return is not None and mean_return != ZERO:
        return_cv = return_std / abs(mean_return) * HUNDRED

    skipped = sum(
        count
        for status, count in status_counts.items()
        if status.startswith("skipped:")
    )

    return WalletIntelligence(
        label=label,
        trades=len(trades),
        buys=sum(1 for trade in trades if trade.side == "buy"),
        sells=sum(1 for trade in trades if trade.side == "sell"),
        backfilled_trades=sum(
            1
            for trade in trades
            if (trade.latency_ms or {}).get("ingest_mode") == "backfill"
        ),
        active_span_hours=span_hours,
        trades_per_day=trades_per_day,
        round_trips=len(round_trips),
        multi_venue_round_trips=sum(
            1 for position in positions if position.is_multi_venue
        ),
        curve_to_pool_round_trips=sum(
            1 for position in positions if position.is_curve_to_pool
        ),
        win_rate_pct=_rate(wins, len(returns)),
        profit_factor=(gross_win / gross_loss if gross_loss > ZERO else None),
        mean_return_pct=mean_return,
        median_return_pct=_median(returns),
        return_std_pct=return_std,
        return_cv_pct=return_cv,
        best_return_pct=max(returns) if returns else None,
        worst_return_pct=min(returns) if returns else None,
        max_consecutive_losses=_max_consecutive_losses(positions),
        mean_multiple=_mean(multiples),
        median_multiple=_median(multiples),
        mean_max_multiple=_mean(max_multiples),
        median_max_multiple=_median(max_multiples),
        mean_holding_seconds=_mean(holding_seconds),
        median_holding_seconds=_median(holding_seconds),
        mean_time_to_peak_seconds=_mean(time_to_peak),
        median_time_to_peak_seconds=_median(time_to_peak),
        entries=len(entries),
        priced_entries=len(post.priced_entries),
        skipped_observations=skipped,
        latency=_latency_stats(trades, entries),
        market_cap_ranges=_range_buckets(market_cap_pairs, MARKET_CAP_BUCKETS),
        liquidity_ranges=_range_buckets(liquidity_pairs, LIQUIDITY_BUCKETS),
        graduation=_graduation_stats(entries, observations, by_entry),
    )


def resolve_wallets(
    database_path: str,
    wallet: str | None = None,
    *,
    read_only: bool = False,
) -> tuple[str, ...]:
    if wallet:
        return (wallet,)
    if WALLET_ADDRESSES:
        return tuple(WALLET_ADDRESSES)
    repository = TradeRepository(database_path, read_only=read_only)
    return tuple(sorted({trade.wallet for trade in repository.get_trades()}))


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _format_rate(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}%"


def _format_multiple(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.3f}x"


def _format_factor(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def _format_seconds(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    seconds = float(value)
    if seconds < 60:
        return f"{seconds:.1f}s"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)}m {remainder:.0f}s"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours}h {minutes}m"


def _format_latency(value: Decimal) -> str:
    return f"{value:.1f} ms"


def format_report(row: WalletIntelligence) -> str:
    lines: list[str] = []
    lines.append(f"Wallet intelligence: {row.label}")
    lines.append(
        f"  trades: {row.trades} ({row.buys} buy / {row.sells} sell) "
        f"over {_format_seconds(row.active_span_hours * 3600 if row.active_span_hours is not None else None)}"
    )
    if row.backfilled_trades:
        lines.append(
            f"  backfilled trades: {row.backfilled_trades} "
            "(excluded from WSS/block latency)"
        )
    if row.trades_per_day is not None:
        lines.append(f"  trade frequency: {row.trades_per_day:.2f} trades/day")
    lines.append("")
    lines.append("  Consistency:")
    lines.append(
        f"    round trips: {row.round_trips}  win rate: {_format_rate(row.win_rate_pct)}  "
        f"profit factor: {_format_factor(row.profit_factor)}"
    )
    lines.append(
        f"    multi-venue round trips: {row.multi_venue_round_trips} "
        f"(curve -> pool: {row.curve_to_pool_round_trips})"
    )
    lines.append(
        f"    return: mean {_format_pct(row.mean_return_pct)} "
        f"median {_format_pct(row.median_return_pct)} "
        f"std {_format_pct(row.return_std_pct)} "
        f"CV {_format_rate(row.return_cv_pct)}"
    )
    lines.append(
        f"    best {_format_pct(row.best_return_pct)} "
        f"worst {_format_pct(row.worst_return_pct)} "
        f"max consecutive losses: {row.max_consecutive_losses}"
    )
    lines.append(
        f"    realized multiple: mean {_format_multiple(row.mean_multiple)} "
        f"median {_format_multiple(row.median_multiple)}  "
        f"max multiple: mean {_format_multiple(row.mean_max_multiple)} "
        f"median {_format_multiple(row.median_max_multiple)}"
    )
    lines.append(
        f"    holding: mean {_format_seconds(row.mean_holding_seconds)} "
        f"median {_format_seconds(row.median_holding_seconds)}  "
        f"time to peak: mean {_format_seconds(row.mean_time_to_peak_seconds)} "
        f"median {_format_seconds(row.median_time_to_peak_seconds)}"
    )
    lines.append("")
    lines.append(
        f"  Entries: {row.entries} (priced {row.priced_entries}, "
        f"stale/skipped {row.skipped_observations})"
    )

    if row.latency:
        lines.append("  Detection latency:")
        for item in row.latency:
            lines.append(
                f"    {item.label}: n={item.count} "
                f"mean={_format_latency(item.mean_ms)} "
                f"median={_format_latency(item.median_ms)} "
                f"p90={_format_latency(item.p90_ms)} "
                f"max={_format_latency(item.max_ms)}"
            )

    lines.append("  Preferred entry market cap:")
    for bucket in row.market_cap_ranges:
        lines.append(
            f"    {bucket.label}: entries={bucket.entries} "
            f"priced={bucket.priced} "
            f"final={_format_pct(bucket.mean_final_return_pct)} "
            f"win={_format_rate(bucket.win_rate_pct)}"
        )

    lines.append("  Preferred entry liquidity:")
    for bucket in row.liquidity_ranges:
        lines.append(
            f"    {bucket.label}: entries={bucket.entries} "
            f"priced={bucket.priced} "
            f"final={_format_pct(bucket.mean_final_return_pct)} "
            f"win={_format_rate(bucket.win_rate_pct)}"
        )

    graduation = row.graduation
    lines.append("  Graduation behavior (within observed window):")
    for label, cohort in (
        ("graduated", graduation.graduated),
        ("not graduated", graduation.not_graduated),
    ):
        lines.append(
            f"    {label}: entries={cohort.entries} priced={cohort.priced} "
            f"final={_format_pct(cohort.mean_final_return_pct)} "
            f"mfe={_format_pct(cohort.mean_max_return_pct)} "
            f"win={_format_rate(cohort.win_rate_pct)}"
        )
    if graduation.unknown_entries:
        lines.append(f"    unknown: {graduation.unknown_entries}")
    return "\n".join(lines)


def format_reports(rows: Sequence[WalletIntelligence]) -> str:
    return "\n\n".join(format_report(row) for row in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Wallet intelligence: consistency, latency, preferred entry ranges, "
            "and graduation behavior."
        )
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
            "Wallet to report; defaults to all configured wallets when several "
            "are configured."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of text.",
    )
    args = parser.parse_args(argv)

    wallets = resolve_wallets(args.database, args.wallet)
    rows = [
        build_intelligence(args.database, wallet, label=f"wallet_{index}")
        for index, wallet in enumerate(wallets, start=1)
    ]
    if args.as_json:
        print(json.dumps([row.to_dict() for row in rows], indent=2))
    else:
        print(format_reports(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
