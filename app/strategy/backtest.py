"""Deterministic backtesting over stored entries and observation checkpoints.

This is the Phase 11 research layer. It does not touch the chain and never
writes to the collector database. It answers a narrow question: if a strategy
copied each stored entry and applied fixed exit rules, what would it have
returned after fees and slippage?

Entry prices come from the wallet's all-in fill (`entry_basis_price`), so the
simulation starts from evidence the collector already recorded. Exit prices come
from the SOL-denominated observation checkpoints. Entries without a SOL basis or
without priced checkpoints are counted as skipped rather than guessed.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.analytics.intelligence import resolve_wallets
from app.config import DATABASE_PATH
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.observation.performance import entry_basis_price

ZERO = Decimal("0")
HUNDRED = Decimal("100")
TEN_THOUSAND = Decimal("10000")


@dataclass(frozen=True)
class BacktestConfig:
    position_sol: Decimal = Decimal("1")
    fee_bps: Decimal = Decimal("100")
    slippage_bps: Decimal = Decimal("50")
    network_fee_sol: Decimal = Decimal("0.000005")
    take_profit_pct: Decimal | None = Decimal("50")
    stop_loss_pct: Decimal | None = Decimal("25")
    max_holding_seconds: int | None = 180
    min_market_cap_sol: Decimal | None = None
    max_market_cap_sol: Decimal | None = None
    min_liquidity_sol: Decimal | None = None
    max_liquidity_sol: Decimal | None = None
    require_graduated: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "position_sol": str(self.position_sol),
            "fee_bps": str(self.fee_bps),
            "slippage_bps": str(self.slippage_bps),
            "network_fee_sol": str(self.network_fee_sol),
            "take_profit_pct": _str(self.take_profit_pct),
            "stop_loss_pct": _str(self.stop_loss_pct),
            "max_holding_seconds": self.max_holding_seconds,
            "min_market_cap_sol": _str(self.min_market_cap_sol),
            "max_market_cap_sol": _str(self.max_market_cap_sol),
            "min_liquidity_sol": _str(self.min_liquidity_sol),
            "max_liquidity_sol": _str(self.max_liquidity_sol),
            "require_graduated": self.require_graduated,
        }


@dataclass(frozen=True)
class BacktestTrade:
    signature: str
    mint: str
    wallet: str
    label: str
    entry_time: datetime | None
    exit_time: datetime | None
    entry_price_sol: Decimal
    exit_price_sol: Decimal | None
    tokens: Decimal
    gross_proceeds_sol: Decimal | None
    fees_sol: Decimal
    net_proceeds_sol: Decimal | None
    pnl_sol: Decimal | None
    return_pct: Decimal | None
    holding_seconds: int | None
    exit_reason: str
    status: str

    @property
    def is_closed(self) -> bool:
        return self.status == "closed"

    @property
    def is_win(self) -> bool:
        return self.pnl_sol is not None and self.pnl_sol > ZERO

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "signature": self.signature,
            "mint": self.mint,
            "wallet": self.label,
            "entry_time": (
                self.entry_time.isoformat() if self.entry_time is not None else None
            ),
            "exit_time": (
                self.exit_time.isoformat() if self.exit_time is not None else None
            ),
            "entry_price_sol": str(self.entry_price_sol),
            "exit_price_sol": _str(self.exit_price_sol),
            "tokens": str(self.tokens),
            "gross_proceeds_sol": _str(self.gross_proceeds_sol),
            "fees_sol": str(self.fees_sol),
            "net_proceeds_sol": _str(self.net_proceeds_sol),
            "pnl_sol": _str(self.pnl_sol),
            "return_pct": _str(self.return_pct),
            "holding_seconds": self.holding_seconds,
            "exit_reason": self.exit_reason,
            "status": self.status,
        }


@dataclass(frozen=True)
class BacktestReport:
    config: BacktestConfig
    trades: tuple[BacktestTrade, ...]
    entries: int
    skipped_unpriced: int
    skipped_no_checkpoints: int
    skipped_filters: int

    @property
    def closed_trades(self) -> tuple[BacktestTrade, ...]:
        return tuple(trade for trade in self.trades if trade.is_closed)

    @property
    def open_trades(self) -> tuple[BacktestTrade, ...]:
        return tuple(trade for trade in self.trades if not trade.is_closed)

    @property
    def wins(self) -> int:
        return sum(1 for trade in self.closed_trades if trade.is_win)

    @property
    def losses(self) -> int:
        return sum(
            1
            for trade in self.closed_trades
            if trade.pnl_sol is not None and trade.pnl_sol <= ZERO
        )

    @property
    def win_rate_pct(self) -> Decimal | None:
        if not self.closed_trades:
            return None
        return Decimal(self.wins) / Decimal(len(self.closed_trades)) * HUNDRED

    @property
    def realized_pnl_sol(self) -> Decimal:
        return sum(
            (trade.pnl_sol for trade in self.closed_trades if trade.pnl_sol is not None),
            ZERO,
        )

    @property
    def unrealized_pnl_sol(self) -> Decimal:
        return sum(
            (trade.pnl_sol for trade in self.open_trades if trade.pnl_sol is not None),
            ZERO,
        )

    @property
    def total_pnl_sol(self) -> Decimal:
        return self.realized_pnl_sol + self.unrealized_pnl_sol

    @property
    def deployed_capital_sol(self) -> Decimal:
        return self.config.position_sol * Decimal(len(self.closed_trades))

    @property
    def roi_pct(self) -> Decimal | None:
        if self.deployed_capital_sol <= ZERO:
            return None
        return self.realized_pnl_sol / self.deployed_capital_sol * HUNDRED

    @property
    def returns(self) -> list[Decimal]:
        return [
            trade.return_pct
            for trade in self.closed_trades
            if trade.return_pct is not None
        ]

    @property
    def mean_return_pct(self) -> Decimal | None:
        values = self.returns
        if not values:
            return None
        return sum(values, ZERO) / Decimal(len(values))

    @property
    def median_return_pct(self) -> Decimal | None:
        values = sorted(self.returns)
        if not values:
            return None
        middle = len(values) // 2
        if len(values) % 2:
            return values[middle]
        return (values[middle - 1] + values[middle]) / Decimal(2)

    @property
    def profit_factor(self) -> Decimal | None:
        gross_win = sum(
            (trade.pnl_sol for trade in self.closed_trades if trade.is_win),
            ZERO,
        )
        gross_loss = abs(
            sum(
                (
                    trade.pnl_sol
                    for trade in self.closed_trades
                    if trade.pnl_sol is not None and trade.pnl_sol < ZERO
                ),
                ZERO,
            )
        )
        if gross_loss <= ZERO:
            return None
        return gross_win / gross_loss

    @property
    def max_drawdown_sol(self) -> Decimal:
        equity = ZERO
        peak = ZERO
        drawdown = ZERO
        for trade in sorted(
            self.closed_trades,
            key=lambda item: (
                item.exit_time.timestamp() if item.exit_time is not None else 0.0
            ),
        ):
            if trade.pnl_sol is None:
                continue
            equity += trade.pnl_sol
            peak = max(peak, equity)
            drawdown = min(drawdown, equity - peak)
        return drawdown

    @property
    def holding_seconds(self) -> list[Decimal]:
        return [
            Decimal(trade.holding_seconds)
            for trade in self.closed_trades
            if trade.holding_seconds is not None
        ]

    @property
    def mean_holding_seconds(self) -> Decimal | None:
        values = self.holding_seconds
        if not values:
            return None
        return sum(values, ZERO) / Decimal(len(values))

    @property
    def median_holding_seconds(self) -> Decimal | None:
        values = sorted(self.holding_seconds)
        if not values:
            return None
        middle = len(values) // 2
        if len(values) % 2:
            return values[middle]
        return (values[middle - 1] + values[middle]) / Decimal(2)

    @property
    def exit_reasons(self) -> dict[str, int]:
        return dict(Counter(trade.exit_reason for trade in self.trades))

    def to_dict(self) -> dict[str, Any]:
        def _str(value: Decimal | None) -> str | None:
            return None if value is None else str(value)

        return {
            "config": self.config.to_dict(),
            "entries": self.entries,
            "trades": len(self.trades),
            "closed": len(self.closed_trades),
            "open": len(self.open_trades),
            "skipped": {
                "unpriced": self.skipped_unpriced,
                "no_checkpoints": self.skipped_no_checkpoints,
                "filters": self.skipped_filters,
            },
            "wins": self.wins,
            "losses": self.losses,
            "win_rate_pct": _str(self.win_rate_pct),
            "realized_pnl_sol": str(self.realized_pnl_sol),
            "unrealized_pnl_sol": str(self.unrealized_pnl_sol),
            "total_pnl_sol": str(self.total_pnl_sol),
            "deployed_capital_sol": str(self.deployed_capital_sol),
            "roi_pct": _str(self.roi_pct),
            "mean_return_pct": _str(self.mean_return_pct),
            "median_return_pct": _str(self.median_return_pct),
            "profit_factor": _str(self.profit_factor),
            "max_drawdown_sol": str(self.max_drawdown_sol),
            "mean_holding_seconds": _str(self.mean_holding_seconds),
            "median_holding_seconds": _str(self.median_holding_seconds),
            "exit_reasons": self.exit_reasons,
            "per_trade": [trade.to_dict() for trade in self.trades],
        }


def _latest_observation(
    observations: Sequence[ObservationSnapshot],
) -> ObservationSnapshot | None:
    return max(observations, key=lambda item: item.elapsed_seconds) if observations else None


def _passes_filters(
    entry: EntrySnapshot,
    latest: ObservationSnapshot | None,
    config: BacktestConfig,
) -> bool:
    market_cap = entry.market_cap_sol_at_entry
    if config.min_market_cap_sol is not None:
        if market_cap is None or market_cap < config.min_market_cap_sol:
            return False
    if config.max_market_cap_sol is not None:
        if market_cap is None or market_cap > config.max_market_cap_sol:
            return False
    liquidity = entry.liquidity_sol_at_entry
    if config.min_liquidity_sol is not None:
        if liquidity is None or liquidity < config.min_liquidity_sol:
            return False
    if config.max_liquidity_sol is not None:
        if liquidity is None or liquidity > config.max_liquidity_sol:
            return False
    if config.require_graduated is not None:
        if latest is None or latest.bonding_curve_complete is None:
            return False
        if bool(latest.bonding_curve_complete) != config.require_graduated:
            return False
    return True


def _exit_reason(
    market_price: Decimal,
    basis: Decimal,
    elapsed_seconds: int,
    config: BacktestConfig,
) -> str | None:
    return_pct = (market_price / basis - Decimal(1)) * HUNDRED
    if (
        config.take_profit_pct is not None
        and return_pct >= config.take_profit_pct
    ):
        return "take_profit"
    if (
        config.stop_loss_pct is not None
        and return_pct <= -config.stop_loss_pct
    ):
        return "stop_loss"
    if (
        config.max_holding_seconds is not None
        and elapsed_seconds >= config.max_holding_seconds
    ):
        return "time"
    return None


def _entry_market_price(entry: EntrySnapshot) -> Decimal | None:
    """Pre-fee curve/AMM fill used as the copier's market entry price."""
    spot = entry.token_price_sol_at_entry
    if spot is not None and spot > ZERO:
        return spot
    return entry_basis_price(entry)


def _simulate(
    entry: EntrySnapshot,
    observations: Sequence[ObservationSnapshot],
    config: BacktestConfig,
    *,
    label: str = "wallet_1",
) -> BacktestTrade | None:
    basis = _entry_market_price(entry)
    if basis is None or basis <= ZERO:
        return None

    ordered = sorted(observations, key=lambda item: item.elapsed_seconds)
    priced = [
        observation
        for observation in ordered
        if observation.price_sol is not None and observation.price_sol > ZERO
    ]
    if not priced:
        return None

    latest = _latest_observation(ordered)
    if not _passes_filters(entry, latest, config):
        return None

    entry_price = basis * (
        Decimal(1) + config.slippage_bps / TEN_THOUSAND
    )
    entry_fee = config.position_sol * config.fee_bps / TEN_THOUSAND
    invested = config.position_sol - entry_fee - config.network_fee_sol
    if invested <= ZERO:
        return None
    tokens = invested / entry_price

    chosen: ObservationSnapshot | None = None
    reason: str | None = None
    for observation in priced:
        triggered = _exit_reason(
            observation.price_sol,  # type: ignore[arg-type]
            basis,
            observation.elapsed_seconds,
            config,
        )
        if triggered is not None:
            chosen = observation
            reason = triggered
            break

    if chosen is None:
        chosen = priced[-1]
        reason = "window_end"

    exit_price = chosen.price_sol * (  # type: ignore[operator]
        Decimal(1) - config.slippage_bps / TEN_THOUSAND
    )
    gross = tokens * exit_price
    exit_fee = gross * config.fee_bps / TEN_THOUSAND
    net = gross - exit_fee - config.network_fee_sol
    pnl = net - config.position_sol
    status = "closed" if reason != "window_end" else "open"
    fees = entry_fee + exit_fee + config.network_fee_sol * Decimal(2)

    return BacktestTrade(
        signature=entry.transaction_signature,
        mint=entry.token_mint,
        wallet=entry.wallet_address,
        label=label,
        entry_time=entry.transaction_time,
        exit_time=chosen.observed_at,
        entry_price_sol=entry_price,
        exit_price_sol=exit_price,
        tokens=tokens,
        gross_proceeds_sol=gross,
        fees_sol=fees,
        net_proceeds_sol=net,
        pnl_sol=pnl,
        return_pct=pnl / config.position_sol * HUNDRED,
        holding_seconds=chosen.elapsed_seconds,
        exit_reason=reason,
        status=status,
    )


def load_backtest_data(
    database_path: str,
    *,
    wallet: str | None = None,
    read_only: bool = False,
) -> tuple[list[EntrySnapshot], dict[str, list[ObservationSnapshot]], dict[str, str]]:
    """Load entries, observations, and wallet labels once for simulations."""
    repository = TradeRepository(database_path, read_only=read_only)
    wallets = resolve_wallets(database_path, wallet, read_only=read_only)
    labels = {
        watched: f"wallet_{index}"
        for index, watched in enumerate(wallets, start=1)
    }

    entries: list[EntrySnapshot] = []
    observations_by_entry: dict[str, list[ObservationSnapshot]] = defaultdict(list)
    for watched in wallets:
        entries.extend(repository.get_entry_snapshots(watched))
        for observation in repository.get_observation_snapshots(wallet=watched):
            observations_by_entry[observation.entry_snapshot_id].append(observation)
    return entries, dict(observations_by_entry), labels


def simulate_entries(
    entries: Sequence[EntrySnapshot],
    observations_by_entry: dict[str, list[ObservationSnapshot]],
    labels: dict[str, str],
    config: BacktestConfig | None = None,
) -> BacktestReport:
    """Run a deterministic backtest over a chosen set of entries."""
    config = config or BacktestConfig()
    entry_list = list(entries)
    trades: list[BacktestTrade] = []
    skipped_unpriced = 0
    skipped_no_checkpoints = 0
    skipped_filters = 0
    for entry in entry_list:
        observations = observations_by_entry.get(entry.entry_key, [])
        latest = _latest_observation(observations)
        basis = _entry_market_price(entry)
        if basis is None or basis <= ZERO:
            skipped_unpriced += 1
            continue
        priced = [
            observation
            for observation in observations
            if observation.price_sol is not None
            and observation.price_sol > ZERO
        ]
        if not priced:
            skipped_no_checkpoints += 1
            continue
        if not _passes_filters(entry, latest, config):
            skipped_filters += 1
            continue
        trade = _simulate(
            entry,
            observations,
            config,
            label=labels.get(entry.wallet_address, "wallet_other"),
        )
        if trade is not None:
            trades.append(trade)

    return BacktestReport(
        config=config,
        trades=tuple(trades),
        entries=len(entry_list),
        skipped_unpriced=skipped_unpriced,
        skipped_no_checkpoints=skipped_no_checkpoints,
        skipped_filters=skipped_filters,
    )


def run_backtest(
    database_path: str,
    *,
    wallet: str | None = None,
    config: BacktestConfig | None = None,
    read_only: bool = False,
) -> BacktestReport:
    config = config or BacktestConfig()
    entries, observations_by_entry, labels = load_backtest_data(
        database_path, wallet=wallet, read_only=read_only
    )
    return simulate_entries(
        entries, observations_by_entry, labels, config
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


def _format_seconds(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{float(value):.1f}s"


def _format_factor(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:.2f}"


def format_report(report: BacktestReport) -> str:
    config = report.config
    lines = [
        "Backtest (copy each stored entry, fixed exit rules)",
        f"  position: {config.position_sol} SOL  "
        f"fee: {config.fee_bps / Decimal(100):.2f}%  "
        f"slippage: {config.slippage_bps / Decimal(100):.2f}%  "
        f"network: {config.network_fee_sol} SOL",
        f"  exits: take-profit {_format_pct(config.take_profit_pct)}  "
        f"stop-loss {_format_pct(config.stop_loss_pct)}  "
        f"max-hold {config.max_holding_seconds}s",
        f"  entries considered: {report.entries}  "
        f"trades: {len(report.trades)} "
        f"(closed {len(report.closed_trades)} / open {len(report.open_trades)})",
        f"  skipped: unpriced {report.skipped_unpriced}, "
        f"no checkpoints {report.skipped_no_checkpoints}, "
        f"filters {report.skipped_filters}",
        "",
        f"  realized PnL: {_format_sol(report.realized_pnl_sol)} SOL  "
        f"unrealized: {_format_sol(report.unrealized_pnl_sol)} SOL  "
        f"total: {_format_sol(report.total_pnl_sol)} SOL",
        f"  ROI (realized / deployed): {_format_pct(report.roi_pct)}  "
        f"deployed: {report.deployed_capital_sol} SOL",
        f"  win rate: {_format_rate(report.win_rate_pct)} "
        f"({report.wins} win / {report.losses} loss)  "
        f"profit factor: {_format_factor(report.profit_factor)}",
        f"  return: mean {_format_pct(report.mean_return_pct)} "
        f"median {_format_pct(report.median_return_pct)}  "
        f"max drawdown: {_format_sol(report.max_drawdown_sol)} SOL",
        f"  holding: mean {_format_seconds(report.mean_holding_seconds)} "
        f"median {_format_seconds(report.median_holding_seconds)}",
        f"  exits: {report.exit_reasons}",
    ]
    if report.trades:
        lines.append("")
        lines.append("Per trade:")
        for trade in report.trades:
            lines.append(
                f"  {trade.signature[:8]} {trade.mint[:8]} {trade.status} "
                f"{trade.exit_reason} "
                f"entry={trade.entry_price_sol:.6g} "
                f"exit={trade.exit_price_sol:.6g} "
                f"pnl={_format_sol(trade.pnl_sol)} SOL "
                f"({_format_pct(trade.return_pct)}) "
                f"hold={trade.holding_seconds}s"
            )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Backtest a copy-entry strategy over stored entries and observations."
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
        "--position-sol",
        type=Decimal,
        default=Decimal("1"),
        help="SOL allocated per simulated trade (default: 1).",
    )
    parser.add_argument(
        "--fee-bps",
        type=Decimal,
        default=Decimal("100"),
        help="Round-trip protocol fee in basis points (default: 100 = 1%%).",
    )
    parser.add_argument(
        "--slippage-bps",
        type=Decimal,
        default=Decimal("50"),
        help="Entry and exit slippage in basis points (default: 50 = 0.5%%).",
    )
    parser.add_argument(
        "--network-fee-sol",
        type=Decimal,
        default=Decimal("0.000005"),
        help="Solana network fee per transaction in SOL.",
    )
    parser.add_argument(
        "--take-profit",
        type=Decimal,
        default=Decimal("50"),
        help="Take-profit threshold in percent (default: 50).",
    )
    parser.add_argument(
        "--stop-loss",
        type=Decimal,
        default=Decimal("25"),
        help="Stop-loss threshold in percent (default: 25).",
    )
    parser.add_argument(
        "--max-holding",
        type=int,
        default=180,
        help="Maximum holding time in seconds (default: 180).",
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

    require_graduated = None
    if args.require_graduated is not None:
        require_graduated = args.require_graduated == "yes"

    config = BacktestConfig(
        position_sol=args.position_sol,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        network_fee_sol=args.network_fee_sol,
        take_profit_pct=args.take_profit,
        stop_loss_pct=args.stop_loss,
        max_holding_seconds=args.max_holding,
        min_market_cap_sol=args.min_market_cap_sol,
        max_market_cap_sol=args.max_market_cap_sol,
        min_liquidity_sol=args.min_liquidity_sol,
        max_liquidity_sol=args.max_liquidity_sol,
        require_graduated=require_graduated,
    )
    report = run_backtest(args.database, wallet=args.wallet, config=config)
    if args.as_json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
