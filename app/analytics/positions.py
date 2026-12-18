"""Reconstruct complete positions from entries, trades, and observations.

A position starts at a buy entry and closes when its tokens are fully sold.
Sells are allocated FIFO across open positions, so partial sells and repeated
entries remain separate historical positions instead of being collapsed by
mint.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.analytics.wallet_stats import buy_gross_sol, sell_net_sol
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
from app.observation.performance import (
    build_entry_performance,
    entry_basis_price,
)

ZERO = Decimal("0")
HUNDRED = Decimal("100")
DUST = Decimal("0.000000001")
_DEFAULT_WALLET = WALLET_ADDRESS if len(WALLET_ADDRESSES) <= 1 else None


def _datetime(timestamp: int | None) -> datetime | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc)


@dataclass(frozen=True)
class Position:
    wallet: str
    mint: str
    entry_signature: str
    entry_program: str
    entry_time: datetime | None
    exit_time: datetime | None
    exit_programs: tuple[str, ...]
    status: str
    tokens_bought: Decimal
    tokens_sold: Decimal
    open_tokens: Decimal
    buy_gross_sol: Decimal
    buy_fee_sol: Decimal
    buy_tx_fee_sol: Decimal
    sell_net_sol: Decimal
    sell_fee_sol: Decimal
    sell_tx_fee_sol: Decimal
    cost_basis_sol: Decimal
    proceeds_sol: Decimal
    realized_pnl_sol: Decimal
    realized_pnl_pct: Decimal | None
    unrealized_pnl_sol: Decimal | None
    total_pnl_sol: Decimal | None
    entry_price_sol: Decimal | None
    exit_price_sol: Decimal | None
    holding_seconds: int | None
    max_multiple: Decimal | None
    time_to_peak_seconds: int | None
    max_drawdown_pct: Decimal | None
    observation_count: int
    latest_price_sol: Decimal | None

    @property
    def is_win(self) -> bool:
        return self.realized_pnl_sol > 0

    @property
    def exit_program(self) -> str | None:
        if not self.exit_programs:
            return None
        return "+".join(self.exit_programs)

    @property
    def is_multi_venue(self) -> bool:
        return bool(self.exit_programs) and any(
            program != self.entry_program for program in self.exit_programs
        )

    @property
    def is_curve_to_pool(self) -> bool:
        return self.entry_program == "pump.fun" and any(
            program != "pump.fun" for program in self.exit_programs
        )

    def to_dict(self, label: str) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "wallet": label,
            "mint": self.mint,
            "entry_signature": self.entry_signature,
            "entry_program": self.entry_program,
            "exit_program": self.exit_program,
            "exit_programs": list(self.exit_programs),
            "is_multi_venue": self.is_multi_venue,
            "is_curve_to_pool": self.is_curve_to_pool,
            "entry_time": (
                self.entry_time.isoformat()
                if self.entry_time is not None
                else None
            ),
            "exit_time": (
                self.exit_time.isoformat()
                if self.exit_time is not None
                else None
            ),
            "status": self.status,
            "tokens_bought": str(self.tokens_bought),
            "tokens_sold": str(self.tokens_sold),
            "open_tokens": str(self.open_tokens),
            "buy_gross_sol": _str(self.buy_gross_sol),
            "buy_fee_sol": _str(self.buy_fee_sol),
            "buy_tx_fee_sol": _str(self.buy_tx_fee_sol),
            "sell_net_sol": _str(self.sell_net_sol),
            "sell_fee_sol": _str(self.sell_fee_sol),
            "sell_tx_fee_sol": _str(self.sell_tx_fee_sol),
            "cost_basis_sol": _str(self.cost_basis_sol),
            "proceeds_sol": _str(self.proceeds_sol),
            "realized_pnl_sol": _str(self.realized_pnl_sol),
            "realized_pnl_pct": _str(self.realized_pnl_pct),
            "unrealized_pnl_sol": _str(self.unrealized_pnl_sol),
            "total_pnl_sol": _str(self.total_pnl_sol),
            "entry_price_sol": _str(self.entry_price_sol),
            "exit_price_sol": _str(self.exit_price_sol),
            "holding_seconds": self.holding_seconds,
            "max_multiple": _str(self.max_multiple),
            "time_to_peak_seconds": self.time_to_peak_seconds,
            "max_drawdown_pct": _str(self.max_drawdown_pct),
            "observation_count": self.observation_count,
            "latest_price_sol": _str(self.latest_price_sol),
        }


@dataclass(frozen=True)
class WalletPositionSummary:
    wallet: str
    positions: int
    closed: int
    partial: int
    open: int
    realized_pnl_sol: Decimal
    unrealized_pnl_sol: Decimal
    win_rate_pct: Decimal | None


@dataclass(frozen=True)
class PositionReport:
    positions: tuple[Position, ...]
    unmatched_sell_tokens: Decimal

    @property
    def multi_venue_positions(self) -> tuple[Position, ...]:
        return tuple(position for position in self.positions if position.is_multi_venue)

    @property
    def curve_to_pool_positions(self) -> tuple[Position, ...]:
        return tuple(
            position for position in self.positions if position.is_curve_to_pool
        )

    def by_wallet(self) -> tuple[WalletPositionSummary, ...]:
        grouped: dict[str, list[Position]] = defaultdict(list)
        for position in self.positions:
            grouped[position.wallet].append(position)

        summaries: list[WalletPositionSummary] = []
        for wallet, positions in grouped.items():
            closed = [p for p in positions if p.status == "closed"]
            wins = sum(1 for p in closed if p.is_win)
            summaries.append(
                WalletPositionSummary(
                    wallet=wallet,
                    positions=len(positions),
                    closed=len(closed),
                    partial=sum(1 for p in positions if p.status == "partial"),
                    open=sum(1 for p in positions if p.status == "open"),
                    realized_pnl_sol=sum(
                        (p.realized_pnl_sol for p in positions), ZERO
                    ),
                    unrealized_pnl_sol=sum(
                        (
                            p.unrealized_pnl_sol
                            for p in positions
                            if p.unrealized_pnl_sol is not None
                        ),
                        ZERO,
                    ),
                    win_rate_pct=(
                        Decimal(wins) / Decimal(len(closed)) * HUNDRED
                        if closed
                        else None
                    ),
                )
            )
        return tuple(sorted(summaries, key=lambda summary: summary.wallet))


class _PositionAccumulator:
    def __init__(self, trade: Trade, entry: EntrySnapshot | None):
        self.entry = entry
        self.wallet = trade.wallet
        self.mint = trade.mint
        self.entry_signature = trade.signature
        self.entry_program = trade.program or "unknown"
        self.entry_key = (
            entry.entry_key
            if entry is not None
            else f"{trade.signature}:{trade.wallet}"
        )
        self.entry_time = (
            entry.transaction_time
            if entry is not None and entry.transaction_time is not None
            else _datetime(trade.timestamp)
        )
        self.tokens_bought = abs(trade.token_amount)
        self.buy_gross_sol = buy_gross_sol(trade)
        self.buy_fee_sol = trade.fee_sol or ZERO
        self.buy_tx_fee_sol = trade.tx_fee_sol or ZERO
        self.tokens_sold = ZERO
        self.sell_net_sol = ZERO
        self.sell_fee_sol = ZERO
        self.sell_tx_fee_sol = ZERO
        self.exit_time: datetime | None = None
        self.exit_programs: list[str] = []

    @property
    def open_tokens(self) -> Decimal:
        remaining = self.tokens_bought - self.tokens_sold
        return remaining if remaining > DUST else ZERO

    def allocate_sell(
        self,
        take: Decimal,
        *,
        sell_tokens: Decimal,
        net_sol: Decimal,
        fee_sol: Decimal,
        tx_fee_sol: Decimal,
        timestamp: int | None,
        program: str | None = None,
    ) -> None:
        share = take / sell_tokens if sell_tokens else ZERO
        self.tokens_sold += take
        self.sell_net_sol += net_sol * share
        self.sell_fee_sol += fee_sol * share
        self.sell_tx_fee_sol += tx_fee_sol * share
        self.exit_time = _datetime(timestamp) or self.exit_time
        if program and program not in self.exit_programs:
            self.exit_programs.append(program)

    def freeze(
        self,
        observations: Sequence[ObservationSnapshot],
        *,
        expected_intervals: Sequence[int] = OBSERVATION_INTERVALS,
    ) -> Position:
        perf = None
        if self.entry is not None:
            perf = build_entry_performance(
                self.entry,
                observations,
                expected_intervals=expected_intervals,
                window_started=bool(observations),
            )
        latest = (
            max(observations, key=lambda item: item.elapsed_seconds)
            if observations
            else None
        )
        latest_price = latest.price_sol if latest is not None else None

        if self.open_tokens <= DUST:
            status = "closed" if self.tokens_sold > DUST else "open"
        else:
            status = "partial" if self.tokens_sold > DUST else "open"

        sold_ratio = (
            min(self.tokens_sold / self.tokens_bought, Decimal(1))
            if self.tokens_bought > ZERO
            else ZERO
        )
        open_ratio = (
            min(self.open_tokens / self.tokens_bought, Decimal(1))
            if self.tokens_bought > ZERO
            else ZERO
        )
        cost_basis = (
            self.buy_gross_sol + self.buy_tx_fee_sol
        ) * sold_ratio
        proceeds = self.sell_net_sol - self.sell_tx_fee_sol
        realized = proceeds - cost_basis
        realized_pct = (
            realized / cost_basis * HUNDRED if cost_basis > ZERO else None
        )

        remaining_cost = (
            self.buy_gross_sol + self.buy_tx_fee_sol
        ) * open_ratio
        unrealized = (
            latest_price * self.open_tokens - remaining_cost
            if latest_price is not None and self.open_tokens > ZERO
            else (ZERO if status == "closed" else None)
        )
        if status == "closed":
            total_pnl = realized
        elif unrealized is not None:
            total_pnl = realized + unrealized
        else:
            total_pnl = None

        holding_end = self.exit_time
        if status != "closed":
            holding_end = (
                latest.observed_at
                if latest is not None
                else (self.exit_time or self.entry_time)
            )
        holding_seconds = (
            int((holding_end - self.entry_time).total_seconds())
            if holding_end is not None and self.entry_time is not None
            else None
        )

        entry_price = (
            self.buy_gross_sol / self.tokens_bought
            if self.tokens_bought > ZERO
            else None
        )
        if self.entry is not None:
            entry_price = entry_basis_price(self.entry) or entry_price
        exit_price = (
            self.sell_net_sol / self.tokens_sold
            if self.tokens_sold > ZERO
            else None
        )

        max_return = perf.max_return_pct if perf is not None else None
        return Position(
            wallet=self.wallet,
            mint=self.mint,
            entry_signature=self.entry_signature,
            entry_program=self.entry_program,
            entry_time=self.entry_time,
            exit_time=self.exit_time,
            exit_programs=tuple(self.exit_programs),
            status=status,
            tokens_bought=self.tokens_bought,
            tokens_sold=self.tokens_sold,
            open_tokens=self.open_tokens,
            buy_gross_sol=self.buy_gross_sol,
            buy_fee_sol=self.buy_fee_sol,
            buy_tx_fee_sol=self.buy_tx_fee_sol,
            sell_net_sol=self.sell_net_sol,
            sell_fee_sol=self.sell_fee_sol,
            sell_tx_fee_sol=self.sell_tx_fee_sol,
            cost_basis_sol=cost_basis,
            proceeds_sol=proceeds,
            realized_pnl_sol=realized,
            realized_pnl_pct=realized_pct,
            unrealized_pnl_sol=unrealized,
            total_pnl_sol=total_pnl,
            entry_price_sol=entry_price,
            exit_price_sol=exit_price,
            holding_seconds=holding_seconds,
            max_multiple=(
                Decimal(1) + max_return / HUNDRED
                if max_return is not None
                else None
            ),
            time_to_peak_seconds=(
                perf.time_to_peak_seconds if perf is not None else None
            ),
            max_drawdown_pct=(
                perf.max_drawdown_pct if perf is not None else None
            ),
            observation_count=len(observations),
            latest_price_sol=latest_price,
        )


def reconstruct_positions(
    database_path: str,
    wallet: str | None = None,
    *,
    read_only: bool = False,
) -> PositionReport:
    repository = TradeRepository(database_path, read_only=read_only)
    trades = repository.get_trades(wallet)
    entries = {
        (entry.transaction_signature, entry.wallet_address): entry
        for entry in repository.get_entry_snapshots(wallet)
    }
    observations: dict[str, list[ObservationSnapshot]] = defaultdict(list)
    for observation in repository.get_observation_snapshots(wallet=wallet):
        observations[observation.entry_snapshot_id].append(observation)
    planned_intervals = repository.get_observation_intervals(wallet)

    grouped: dict[tuple[str, str], list[Trade]] = defaultdict(list)
    for trade in trades:
        grouped[(trade.wallet, trade.mint)].append(trade)

    positions: list[Position] = []
    unmatched = ZERO

    for group in grouped.values():
        group.sort(key=lambda item: (item.timestamp or 0, item.signature))
        open_positions: list[_PositionAccumulator] = []
        for trade in group:
            tokens = abs(trade.token_amount)
            if trade.side == "buy":
                open_positions.append(
                    _PositionAccumulator(
                        trade, entries.get((trade.signature, trade.wallet))
                    )
                )
                continue
            if trade.side != "sell" or tokens <= ZERO:
                continue

            remaining = tokens
            net_sol = sell_net_sol(trade)
            fee_sol = trade.fee_sol or ZERO
            tx_fee_sol = trade.tx_fee_sol or ZERO
            while remaining > DUST and open_positions:
                position = open_positions[0]
                take = min(position.open_tokens, remaining)
                if take <= DUST:
                    open_positions.pop(0)
                    continue
                position.allocate_sell(
                    take,
                    sell_tokens=tokens,
                    net_sol=net_sol,
                    fee_sol=fee_sol,
                    tx_fee_sol=tx_fee_sol,
                    timestamp=trade.timestamp,
                    program=trade.program,
                )
                remaining -= take
                if position.open_tokens <= DUST:
                    positions.append(
                        position.freeze(
                            observations.get(
                                position.entry_key, []
                            ),
                            expected_intervals=planned_intervals.get(
                                position.entry_key,
                                OBSERVATION_INTERVALS,
                            ),
                        )
                    )
                    open_positions.pop(0)
            if remaining > DUST:
                unmatched += remaining

        for accumulator in open_positions:
            positions.append(
                accumulator.freeze(
                    observations.get(accumulator.entry_key, []),
                    expected_intervals=planned_intervals.get(
                        accumulator.entry_key,
                        OBSERVATION_INTERVALS,
                    ),
                )
            )

    positions.sort(
        key=lambda position: (
            position.entry_time or datetime.min.replace(tzinfo=timezone.utc),
            position.entry_signature,
        )
    )
    return PositionReport(
        positions=tuple(positions),
        unmatched_sell_tokens=unmatched,
    )


def _labels(wallets: Sequence[str]) -> dict[str, str]:
    return {wallet: f"wallet_{index}" for index, wallet in enumerate(wallets, 1)}


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def _format_sol(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.9f}"


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "n/a"
    return value.strftime("%m-%d %H:%M:%S")


def _format_holding(seconds: int | None) -> str:
    if seconds is None:
        return "n/a"
    return f"{seconds}s"


def _format_multiple(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}x"


def _format_peak(seconds: int | None) -> str:
    return f"T+{seconds}s" if seconds is not None else "n/a"


def _format_venue(position: Position) -> str:
    exit_program = position.exit_program
    if exit_program is None or exit_program == position.entry_program:
        return position.entry_program
    return f"{position.entry_program} -> {exit_program}"


def format_report(
    report: PositionReport,
    wallets: Sequence[str] | None = None,
) -> str:
    labels = _labels(wallets or WALLET_ADDRESSES)

    def label(wallet: str) -> str:
        return labels.get(wallet, "wallet_other")

    lines: list[str] = [
        f"Positions: {len(report.positions)}",
        f"Unmatched sell tokens: {report.unmatched_sell_tokens}",
        (
            "Multi-venue round trips: "
            f"{len(report.multi_venue_positions)} "
            f"(curve -> pool: {len(report.curve_to_pool_positions)})"
        ),
        "",
        "| Wallet | Positions | Closed | Partial | Open | Realized PnL | Unrealized | Win rate |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for summary in report.by_wallet():
        lines.append(
            f"| {label(summary.wallet)} | {summary.positions} | "
            f"{summary.closed} | {summary.partial} | {summary.open} | "
            f"{_format_sol(summary.realized_pnl_sol)} | "
            f"{_format_sol(summary.unrealized_pnl_sol)} | "
            f"{_format_pct(summary.win_rate_pct)} |"
        )

    lines.extend(
        [
            "",
            "| Wallet | Mint | Venue | Entry | Exit | Held | Bought | Sold | "
            "Open | Cost | Proceeds | Realized | PnL % | Max | Peak | Status |",
            "|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ]
    )
    for position in report.positions:
        lines.append(
            f"| {label(position.wallet)} | {position.mint[:8]} | "
            f"{_format_venue(position)} | "
            f"{_format_time(position.entry_time)} | "
            f"{_format_time(position.exit_time)} | "
            f"{_format_holding(position.holding_seconds)} | "
            f"{position.tokens_bought:.4f} | {position.tokens_sold:.4f} | "
            f"{position.open_tokens:.4f} | "
            f"{_format_sol(position.cost_basis_sol)} | "
            f"{_format_sol(position.proceeds_sol)} | "
            f"{_format_sol(position.realized_pnl_sol)} | "
            f"{_format_pct(position.realized_pnl_pct)} | "
            f"{_format_multiple(position.max_multiple)} | "
            f"{_format_peak(position.time_to_peak_seconds)} | "
            f"{position.status} |"
        )
    return "\n".join(lines)


def report_to_dict(
    report: PositionReport,
    wallets: Sequence[str] | None = None,
) -> dict[str, Any]:
    labels = _labels(wallets or WALLET_ADDRESSES)

    def label(wallet: str) -> str:
        return labels.get(wallet, "wallet_other")

    return {
        "positions": len(report.positions),
        "unmatched_sell_tokens": str(report.unmatched_sell_tokens),
        "multi_venue_positions": len(report.multi_venue_positions),
        "curve_to_pool_positions": len(report.curve_to_pool_positions),
        "wallets": [
            {
                "wallet": label(summary.wallet),
                "positions": summary.positions,
                "closed": summary.closed,
                "partial": summary.partial,
                "open": summary.open,
                "realized_pnl_sol": str(summary.realized_pnl_sol),
                "unrealized_pnl_sol": str(summary.unrealized_pnl_sol),
                "win_rate_pct": (
                    str(summary.win_rate_pct)
                    if summary.win_rate_pct is not None
                    else None
                ),
            }
            for summary in report.by_wallet()
        ],
        "rows": [
            position.to_dict(label(position.wallet))
            for position in report.positions
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Reconstruct complete positions and exits."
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
        help="Emit machine-readable JSON.",
    )
    args = parser.parse_args(argv)

    report = reconstruct_positions(args.database, args.wallet)
    if args.as_json:
        print(json.dumps(report_to_dict(report), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
