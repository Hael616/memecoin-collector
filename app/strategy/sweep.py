"""Parameter sweep and walk-forward backtesting over stored evidence.

The single-run backtest remains the primitive. This module reuses it to:
- evaluate a deterministic cartesian grid of exit and cost parameters,
- summarize sensitivity to fees, slippage, and exit rules,
- split entries by time into expanding train/test folds and evaluate the
  best training configuration on each following test period.
"""

from __future__ import annotations

import argparse
import itertools
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from app.config import DATABASE_PATH
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.strategy.backtest import (
    BacktestConfig,
    BacktestReport,
    load_backtest_data,
    simulate_entries,
)

ZERO = Decimal("0")
FACTORS = (
    "fee_bps",
    "slippage_bps",
    "take_profit_pct",
    "stop_loss_pct",
    "max_holding_seconds",
)


@dataclass(frozen=True)
class SweepGrid:
    take_profit_pct: tuple[Decimal | None, ...] = (
        Decimal("25"),
        Decimal("50"),
        Decimal("100"),
    )
    stop_loss_pct: tuple[Decimal | None, ...] = (
        Decimal("10"),
        Decimal("25"),
        Decimal("50"),
    )
    max_holding_seconds: tuple[int | None, ...] = (60, 180)
    fee_bps: tuple[Decimal, ...] = (Decimal("0"), Decimal("100"))
    slippage_bps: tuple[Decimal, ...] = (Decimal("0"), Decimal("50"))

    def configs(self, base: BacktestConfig) -> list[BacktestConfig]:
        variants: list[BacktestConfig] = []
        for tp, sl, hold, fee, slip in itertools.product(
            self.take_profit_pct,
            self.stop_loss_pct,
            self.max_holding_seconds,
            self.fee_bps,
            self.slippage_bps,
        ):
            variants.append(
                replace(
                    base,
                    take_profit_pct=tp,
                    stop_loss_pct=sl,
                    max_holding_seconds=hold,
                    fee_bps=fee,
                    slippage_bps=slip,
                )
            )
        return variants


@dataclass(frozen=True)
class SweepMetrics:
    entries: int
    trades: int
    closed: int
    open: int
    skipped_unpriced: int
    skipped_no_checkpoints: int
    skipped_filters: int
    realized_pnl_sol: Decimal
    unrealized_pnl_sol: Decimal
    total_pnl_sol: Decimal
    mean_return_pct: Decimal | None
    win_rate_pct: Decimal | None
    profit_factor: Decimal | None
    max_drawdown_sol: Decimal

    @classmethod
    def from_report(cls, report: BacktestReport) -> "SweepMetrics":
        return cls(
            entries=report.entries,
            trades=len(report.trades),
            closed=len(report.closed_trades),
            open=len(report.open_trades),
            skipped_unpriced=report.skipped_unpriced,
            skipped_no_checkpoints=report.skipped_no_checkpoints,
            skipped_filters=report.skipped_filters,
            realized_pnl_sol=report.realized_pnl_sol,
            unrealized_pnl_sol=report.unrealized_pnl_sol,
            total_pnl_sol=report.total_pnl_sol,
            mean_return_pct=report.mean_return_pct,
            win_rate_pct=report.win_rate_pct,
            profit_factor=report.profit_factor,
            max_drawdown_sol=report.max_drawdown_sol,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": self.entries,
            "trades": self.trades,
            "closed": self.closed,
            "open": self.open,
            "skipped_unpriced": self.skipped_unpriced,
            "skipped_no_checkpoints": self.skipped_no_checkpoints,
            "skipped_filters": self.skipped_filters,
            "realized_pnl_sol": str(self.realized_pnl_sol),
            "unrealized_pnl_sol": str(self.unrealized_pnl_sol),
            "total_pnl_sol": str(self.total_pnl_sol),
            "mean_return_pct": _str(self.mean_return_pct),
            "win_rate_pct": _str(self.win_rate_pct),
            "profit_factor": _str(self.profit_factor),
            "max_drawdown_sol": str(self.max_drawdown_sol),
        }


@dataclass(frozen=True)
class SweepRow:
    config: BacktestConfig
    metrics: SweepMetrics

    def to_dict(self) -> dict[str, Any]:
        return {"config": self.config.to_dict(), **self.metrics.to_dict()}


@dataclass(frozen=True)
class FactorSensitivity:
    factor: str
    value: str
    configs: int
    entries: int
    mean_closed_trades: Decimal
    mean_realized_pnl_sol: Decimal
    mean_total_pnl_sol: Decimal
    mean_return_pct: Decimal | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "factor": self.factor,
            "value": self.value,
            "configs": self.configs,
            "entries": self.entries,
            "mean_closed_trades": str(self.mean_closed_trades),
            "mean_realized_pnl_sol": str(self.mean_realized_pnl_sol),
            "mean_total_pnl_sol": str(self.mean_total_pnl_sol),
            "mean_return_pct": _str(self.mean_return_pct),
        }


@dataclass(frozen=True)
class WalkForwardFold:
    fold: int
    train_entries: int
    test_entries: int
    train_start: str | None
    train_end: str | None
    test_start: str | None
    test_end: str | None
    selected_config: BacktestConfig
    train: SweepMetrics
    test: SweepMetrics

    def to_dict(self) -> dict[str, Any]:
        return {
            "fold": self.fold,
            "train_entries": self.train_entries,
            "test_entries": self.test_entries,
            "train_start": self.train_start,
            "train_end": self.train_end,
            "test_start": self.test_start,
            "test_end": self.test_end,
            "selected_config": self.selected_config.to_dict(),
            "train": self.train.to_dict(),
            "test": self.test.to_dict(),
        }


@dataclass(frozen=True)
class ParameterSweepReport:
    base_config: BacktestConfig
    configs_count: int
    entries_total: int
    rows: tuple[SweepRow, ...]
    sensitivity: tuple[FactorSensitivity, ...]
    folds_requested: int
    folds: tuple[WalkForwardFold, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_config": self.base_config.to_dict(),
            "configs": self.configs_count,
            "entries": self.entries_total,
            "walk_forward": {
                "folds_requested": self.folds_requested,
                "folds": [fold.to_dict() for fold in self.folds],
            },
            "sensitivity": [item.to_dict() for item in self.sensitivity],
            "rows": [row.to_dict() for row in self.rows],
        }


def _str(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _mean(values: Sequence[Decimal]) -> Decimal | None:
    if not values:
        return None
    return sum(values, ZERO) / Decimal(len(values))


def _config_sort_key(config: BacktestConfig) -> tuple[Decimal, ...]:
    def _number(value: Decimal | int | None) -> Decimal:
        if value is None:
            return Decimal("-1e30")
        return Decimal(str(value))

    return (
        _number(config.fee_bps),
        _number(config.slippage_bps),
        _number(config.take_profit_pct),
        _number(config.stop_loss_pct),
        _number(config.max_holding_seconds),
    )


def _row_sort_key(row: SweepRow) -> tuple[Any, ...]:
    mean_return = (
        row.metrics.mean_return_pct
        if row.metrics.mean_return_pct is not None
        else Decimal("-1e30")
    )
    return (
        -row.metrics.total_pnl_sol,
        -row.metrics.realized_pnl_sol,
        -mean_return,
        _config_sort_key(row.config),
    )


def _value_label(value: object) -> str:
    if value is None:
        return "none"
    return str(value)


def _value_sort_key(value: object) -> tuple[int, Decimal]:
    if value is None:
        return (2, ZERO)
    if isinstance(value, (Decimal, int)):
        return (0, Decimal(str(value)))
    return (1, ZERO)


def _factor_sensitivity(
    rows: Sequence[SweepRow],
) -> tuple[FactorSensitivity, ...]:
    results: list[FactorSensitivity] = []
    for factor in FACTORS:
        grouped: dict[object, list[SweepRow]] = defaultdict(list)
        for row in rows:
            grouped[getattr(row.config, factor)].append(row)
        if len(grouped) <= 1:
            continue
        for value in sorted(grouped, key=_value_sort_key):
            group = grouped[value]
            returns = [
                row.metrics.mean_return_pct
                for row in group
                if row.metrics.mean_return_pct is not None
            ]
            results.append(
                FactorSensitivity(
                    factor=factor,
                    value=_value_label(value),
                    configs=len(group),
                    entries=max(row.metrics.entries for row in group),
                    mean_closed_trades=_mean(
                        [Decimal(row.metrics.closed) for row in group]
                    )
                    or ZERO,
                    mean_realized_pnl_sol=_mean(
                        [row.metrics.realized_pnl_sol for row in group]
                    )
                    or ZERO,
                    mean_total_pnl_sol=_mean(
                        [row.metrics.total_pnl_sol for row in group]
                    )
                    or ZERO,
                    mean_return_pct=_mean(returns),
                )
            )
    return tuple(results)


def _entry_sort_key(entry: EntrySnapshot) -> tuple[Any, ...]:
    timestamp = entry.transaction_time or datetime.min.replace(
        tzinfo=timezone.utc
    )
    return (
        timestamp,
        entry.transaction_signature,
        entry.wallet_address,
    )


def _time_text(entry: EntrySnapshot) -> str | None:
    if entry.transaction_time is None:
        return None
    return entry.transaction_time.isoformat()


def walk_forward_splits(
    entries: Sequence[EntrySnapshot], *, folds: int = 3
) -> list[tuple[list[EntrySnapshot], list[EntrySnapshot]]]:
    """Split time-ordered entries into expanding train/test folds."""
    ordered = sorted(entries, key=_entry_sort_key)
    count = len(ordered)
    if folds <= 0 or count < 2:
        return []
    effective = min(folds, count - 1)
    segment = max(1, count // (effective + 1))
    splits: list[tuple[list[EntrySnapshot], list[EntrySnapshot]]] = []
    for index in range(effective):
        test_start = segment * (index + 1)
        if test_start >= count:
            break
        test_end = (
            count if index == effective - 1 else segment * (index + 2)
        )
        train = ordered[:test_start]
        test = ordered[test_start:test_end]
        if not train or not test:
            continue
        splits.append((train, test))
    return splits


def _report_selection_key(report: BacktestReport) -> tuple[Any, ...]:
    mean_return = (
        report.mean_return_pct
        if report.mean_return_pct is not None
        else Decimal("-1e30")
    )
    return (
        -report.total_pnl_sol,
        -report.realized_pnl_sol,
        -mean_return,
        _config_sort_key(report.config),
    )


def run_walk_forward(
    entries: Sequence[EntrySnapshot],
    observations_by_entry: dict[str, list[ObservationSnapshot]],
    labels: dict[str, str],
    configs: Sequence[BacktestConfig],
    *,
    folds: int = 3,
) -> list[WalkForwardFold]:
    splits = walk_forward_splits(entries, folds=folds)
    if not splits:
        return []
    if not configs:
        raise ValueError("walk-forward requires at least one configuration")
    results: list[WalkForwardFold] = []
    for index, (train_entries, test_entries) in enumerate(splits, start=1):
        train_reports = [
            simulate_entries(
                train_entries, observations_by_entry, labels, config
            )
            for config in configs
        ]
        best = min(train_reports, key=_report_selection_key)
        test_report = simulate_entries(
            test_entries,
            observations_by_entry,
            labels,
            best.config,
        )
        results.append(
            WalkForwardFold(
                fold=index,
                train_entries=len(train_entries),
                test_entries=len(test_entries),
                train_start=_time_text(train_entries[0]),
                train_end=_time_text(train_entries[-1]),
                test_start=_time_text(test_entries[0]),
                test_end=_time_text(test_entries[-1]),
                selected_config=best.config,
                train=SweepMetrics.from_report(best),
                test=SweepMetrics.from_report(test_report),
            )
        )
    return results


def run_sweep(
    database_path: str,
    *,
    wallet: str | None = None,
    base_config: BacktestConfig | None = None,
    grid: SweepGrid | None = None,
    folds: int = 3,
) -> ParameterSweepReport:
    base = base_config or BacktestConfig()
    grid = grid or SweepGrid()
    configs = grid.configs(base)
    if not configs:
        raise ValueError("grid must produce at least one configuration")

    entries, observations_by_entry, labels = load_backtest_data(
        database_path, wallet=wallet
    )
    rows: list[SweepRow] = []
    for config in configs:
        report = simulate_entries(
            entries, observations_by_entry, labels, config
        )
        rows.append(
            SweepRow(config=config, metrics=SweepMetrics.from_report(report))
        )
    rows.sort(key=_row_sort_key)

    walk_forward_folds = (
        run_walk_forward(
            entries,
            observations_by_entry,
            labels,
            configs,
            folds=folds,
        )
        if folds > 0
        else []
    )
    return ParameterSweepReport(
        base_config=base,
        configs_count=len(configs),
        entries_total=len(entries),
        rows=tuple(rows),
        sensitivity=_factor_sensitivity(rows),
        folds_requested=folds,
        folds=tuple(walk_forward_folds),
    )


def _format_sol(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.9f}"


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _format_rate(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}%"


def _config_short(config: BacktestConfig) -> str:
    tp = "off" if config.take_profit_pct is None else str(config.take_profit_pct)
    sl = "off" if config.stop_loss_pct is None else str(config.stop_loss_pct)
    hold = (
        "off"
        if config.max_holding_seconds is None
        else str(config.max_holding_seconds)
    )
    return (
        f"TP={tp} SL={sl} H={hold} "
        f"F={config.fee_bps} S={config.slippage_bps}"
    )


def format_report(report: ParameterSweepReport, *, top: int = 10) -> str:
    lines = [
        "Parameter sweep / walk-forward backtest",
        f"  entries: {report.entries_total}  configs: {report.configs_count}  "
        f"walk-forward folds: {len(report.folds)} (requested {report.folds_requested})",
        "",
        "Top configurations (sorted by total PnL):",
        "| # | TP | SL | Hold | Fee bps | Slip bps | Entries | Closed | Open | Total PnL | Realized | Mean ret | Win rate | Max DD |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    display_rows = (
        report.rows if top <= 0 else report.rows[:top]
    )
    for index, row in enumerate(display_rows, start=1):
        config = row.config
        metrics = row.metrics
        tp = "off" if config.take_profit_pct is None else str(config.take_profit_pct)
        sl = "off" if config.stop_loss_pct is None else str(config.stop_loss_pct)
        hold = (
            "off"
            if config.max_holding_seconds is None
            else str(config.max_holding_seconds)
        )
        lines.append(
            f"| {index} | {tp} | {sl} | {hold} | {config.fee_bps} | "
            f"{config.slippage_bps} | {metrics.entries} | "
            f"{metrics.closed} | {metrics.open} | "
            f"{_format_sol(metrics.total_pnl_sol)} | "
            f"{_format_sol(metrics.realized_pnl_sol)} | "
            f"{_format_pct(metrics.mean_return_pct)} | "
            f"{_format_rate(metrics.win_rate_pct)} | "
            f"{_format_sol(metrics.max_drawdown_sol)} |"
        )
    if len(report.rows) > len(display_rows):
        lines.append(
            f"... {len(report.rows) - len(display_rows)} more rows in --json"
        )

    if report.sensitivity:
        lines.append("")
        lines.append("Sensitivity (mean across configs sharing a value):")
        for item in report.sensitivity:
            lines.append(
                f"  {item.factor}={item.value}: configs={item.configs} "
                f"entries={item.entries} "
                f"mean_closed={item.mean_closed_trades:.2f} "
                f"mean_total={_format_sol(item.mean_total_pnl_sol)} "
                f"mean_realized={_format_sol(item.mean_realized_pnl_sol)} "
                f"mean_ret={_format_pct(item.mean_return_pct)}"
            )

    lines.append("")
    if report.folds_requested <= 0:
        lines.append("Walk-forward: disabled")
    elif not report.folds:
        lines.append(
            "Walk-forward: no folds generated "
            "(need at least 2 entries and folds > 0)"
        )
    else:
        lines.append("Walk-forward (selected by total PnL on train):")
        lines.append(
            "| Fold | Train | Test | Selected | Train total | Test total | "
            "Test realized | Test mean ret | Test win | Closed train/test |"
        )
        lines.append(
            "|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|"
        )
        for fold in report.folds:
            lines.append(
                f"| {fold.fold} | {fold.train_entries} | "
                f"{fold.test_entries} | {_config_short(fold.selected_config)} | "
                f"{_format_sol(fold.train.total_pnl_sol)} | "
                f"{_format_sol(fold.test.total_pnl_sol)} | "
                f"{_format_sol(fold.test.realized_pnl_sol)} | "
                f"{_format_pct(fold.test.mean_return_pct)} | "
                f"{_format_rate(fold.test.win_rate_pct)} | "
                f"{fold.train.closed}/{fold.test.closed} |"
            )
    return "\n".join(lines)


def _parse_decimal_grid(
    raw: str, *, allow_none: bool = False
) -> tuple[Decimal | None, ...]:
    values: list[Decimal | None] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if part.lower() in {"none", "off", "disabled"}:
            if allow_none:
                values.append(None)
            continue
        try:
            values.append(Decimal(part))
        except InvalidOperation as error:
            raise ValueError(f"invalid decimal grid value: {part}") from error
    if not values:
        raise ValueError("grid must contain at least one value")
    return tuple(values)


def _parse_int_grid(
    raw: str, *, allow_none: bool = False
) -> tuple[int | None, ...]:
    values: list[int | None] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if part.lower() in {"none", "off", "disabled"}:
            if allow_none:
                values.append(None)
            continue
        try:
            values.append(int(part))
        except ValueError as error:
            raise ValueError(f"invalid integer grid value: {part}") from error
    if not values:
        raise ValueError("grid must contain at least one value")
    return tuple(values)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run a parameter sweep and walk-forward backtest over stored entries."
        )
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Path to the SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--wallet",
        default=None,
        help="Wallet to backtest; defaults to all configured wallets.",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        help="Number of top configurations to print in text mode (default: 10).",
    )
    parser.add_argument(
        "--folds",
        type=int,
        default=3,
        help="Walk-forward folds; 0 disables walk-forward (default: 3).",
    )
    parser.add_argument(
        "--take-profit-grid",
        default="25,50,100",
        help="Comma-separated take-profit percentages (default: 25,50,100).",
    )
    parser.add_argument(
        "--stop-loss-grid",
        default="10,25,50",
        help="Comma-separated stop-loss percentages (default: 10,25,50).",
    )
    parser.add_argument(
        "--max-holding-grid",
        default="60,180",
        help="Comma-separated max holding seconds (default: 60,180).",
    )
    parser.add_argument(
        "--fee-bps-grid",
        default="0,100",
        help="Comma-separated fee bps values (default: 0,100).",
    )
    parser.add_argument(
        "--slippage-bps-grid",
        default="0,50",
        help="Comma-separated slippage bps values (default: 0,50).",
    )
    parser.add_argument(
        "--position-sol",
        type=Decimal,
        default=Decimal("1"),
        help="SOL allocated per simulated trade (default: 1).",
    )
    parser.add_argument(
        "--network-fee-sol",
        type=Decimal,
        default=Decimal("0.000005"),
        help="Solana network fee per transaction in SOL.",
    )
    parser.add_argument("--min-market-cap-sol", type=Decimal, default=None)
    parser.add_argument("--max-market-cap-sol", type=Decimal, default=None)
    parser.add_argument("--min-liquidity-sol", type=Decimal, default=None)
    parser.add_argument("--max-liquidity-sol", type=Decimal, default=None)
    parser.add_argument(
        "--require-graduated",
        choices=("yes", "no"),
        default=None,
        help="Only backtest entries whose token graduated (yes) or did not (no).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON instead of text.",
    )
    args = parser.parse_args(argv)

    try:
        grid = SweepGrid(
            take_profit_pct=_parse_decimal_grid(
                args.take_profit_grid, allow_none=True
            ),
            stop_loss_pct=_parse_decimal_grid(
                args.stop_loss_grid, allow_none=True
            ),
            max_holding_seconds=_parse_int_grid(
                args.max_holding_grid, allow_none=True
            ),
            fee_bps=tuple(
                value
                for value in _parse_decimal_grid(args.fee_bps_grid)
                if value is not None
            ),
            slippage_bps=tuple(
                value
                for value in _parse_decimal_grid(args.slippage_bps_grid)
                if value is not None
            ),
        )
    except ValueError as error:
        parser.error(str(error))

    require_graduated = None
    if args.require_graduated is not None:
        require_graduated = args.require_graduated == "yes"
    base_config = BacktestConfig(
        position_sol=args.position_sol,
        network_fee_sol=args.network_fee_sol,
        min_market_cap_sol=args.min_market_cap_sol,
        max_market_cap_sol=args.max_market_cap_sol,
        min_liquidity_sol=args.min_liquidity_sol,
        max_liquidity_sol=args.max_liquidity_sol,
        require_graduated=require_graduated,
    )
    report = run_sweep(
        args.database,
        wallet=args.wallet,
        base_config=base_config,
        grid=grid,
        folds=args.folds,
    )
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report, top=args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
