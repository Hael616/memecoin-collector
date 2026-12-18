"""Wallet trade performance using all-in SOL cost basis.

Unlike curve-price comparisons, this module treats a buy's `gross_sol` (the
full wallet debit before Pump.fun fees) as the cost basis and a sell's
`net_sol` (proceeds after Pump.fun fees) as the return. Pump.fun protocol and
creator fees are already inside those two amounts.

All-in realized PnL also subtracts Solana network fees. The pre-network-fee
PnL is reported separately so the two bases cannot be confused. Temporary
associated-token-account rent is excluded because it is recoverable.

Older rows that predate gross/fee/net accounting still work through a
documented fallback, but they cannot recover the buy-side fee exactly.
"""

import argparse
import json
from dataclasses import dataclass
from decimal import Decimal

from app.config import DATABASE_PATH, WALLET_ADDRESS, WALLET_ADDRESSES
from app.database.repositories import TradeRepository
from app.models.trade import Trade

ZERO = Decimal("0")
HUNDRED = Decimal("100")
_DUST = Decimal("0.000000001")
_DEFAULT_WALLET = WALLET_ADDRESS if len(WALLET_ADDRESSES) <= 1 else None


def _decimal(value: object) -> Decimal:
    if value is None:
        return ZERO
    return Decimal(str(value))


def buy_gross_sol(trade: Trade) -> Decimal:
    """All-in SOL paid by the wallet before Pump.fun fees.

    New rows carry `gross_sol`. Legacy rows fall back to the curve amount plus
    the recorded fee, or just the curve amount when the fee is unknown.
    """
    if trade.gross_sol is not None:
        return _decimal(trade.gross_sol)
    if trade.net_sol is not None:
        return _decimal(trade.net_sol) + _decimal(trade.fee_sol)
    return _decimal(trade.sol_amount) + _decimal(trade.fee_sol)


def sell_net_sol(trade: Trade) -> Decimal:
    """SOL returned to the wallet after Pump.fun fees (before network fee)."""
    if trade.net_sol is not None:
        return _decimal(trade.net_sol)
    if trade.gross_sol is not None:
        return _decimal(trade.gross_sol) - _decimal(trade.fee_sol)
    return _decimal(trade.sol_amount) - _decimal(trade.fee_sol)


@dataclass(frozen=True)
class MintPerformance:
    """Aggregated buys and sells for one mint.

    When only part of a position has been sold, the buy cost is allocated
    proportionally to the sold token share. Network fees are allocated the same
    way, which keeps partial and full round trips on one consistent basis.
    """

    mint: str
    buy_count: int = 0
    sell_count: int = 0
    tokens_bought: Decimal = ZERO
    tokens_sold: Decimal = ZERO
    buy_gross_sol: Decimal = ZERO
    buy_fee_sol: Decimal = ZERO
    buy_tx_fee_sol: Decimal = ZERO
    sell_net_sol: Decimal = ZERO
    sell_fee_sol: Decimal = ZERO
    sell_tx_fee_sol: Decimal = ZERO

    @property
    def open_tokens(self) -> Decimal:
        remaining = self.tokens_bought - self.tokens_sold
        return remaining if remaining > _DUST else ZERO

    @property
    def is_open(self) -> bool:
        return self.open_tokens > ZERO

    @property
    def is_unmatched(self) -> bool:
        """A sell with no recorded buy cannot be costed and must not be profit."""
        return self.sell_count > 0 and self.buy_count == 0

    @property
    def unmatched_sell_tokens(self) -> Decimal:
        """Sold tokens that no recorded buy covers.

        These can only come from transfers, airdrops, or buys before the
        collection window. Their proceeds are not costed and must not be
        counted as profit.
        """
        if self.tokens_sold <= 0:
            return ZERO
        if self.buy_count == 0 or self.tokens_bought <= 0:
            return self.tokens_sold
        excess = self.tokens_sold - self.tokens_bought
        return excess if excess > _DUST else ZERO

    @property
    def matched_sell_tokens(self) -> Decimal:
        """Sold tokens covered by a recorded buy."""
        return max(self.tokens_sold - self.unmatched_sell_tokens, ZERO)

    @property
    def matched_sell_ratio(self) -> Decimal:
        """Share of sell proceeds attributable to costed tokens."""
        if self.tokens_sold <= 0 or self.buy_count == 0:
            return ZERO
        return min(self.matched_sell_tokens / self.tokens_sold, Decimal(1))

    @property
    def has_unmatched_sells(self) -> bool:
        return self.unmatched_sell_tokens > ZERO

    @property
    def unmatched_sell_net_sol(self) -> Decimal:
        """Net SOL received for sold tokens that no recorded buy covers."""
        if self.tokens_sold <= 0:
            return ZERO
        net = self.sell_net_sol - self.sell_tx_fee_sol
        return net * (Decimal(1) - self.matched_sell_ratio)

    @property
    def sold_ratio(self) -> Decimal:
        if self.tokens_bought <= 0:
            return ZERO
        return min(self.tokens_sold / self.tokens_bought, Decimal(1))

    @property
    def cost_basis_sol(self) -> Decimal:
        """All-in cost of the tokens that were sold."""
        if self.is_unmatched:
            return ZERO
        return (self.buy_gross_sol + self.buy_tx_fee_sol) * self.sold_ratio

    @property
    def proceeds_sol(self) -> Decimal:
        """Net SOL received for the costed (matched) sold tokens."""
        return (self.sell_net_sol - self.sell_tx_fee_sol) * self.matched_sell_ratio

    @property
    def realized_pnl_sol(self) -> Decimal:
        if self.sell_count == 0 or self.is_unmatched:
            return ZERO
        return self.proceeds_sol - self.cost_basis_sol

    @property
    def realized_pnl_pct(self) -> Decimal | None:
        if self.cost_basis_sol <= 0:
            return None
        return self.realized_pnl_sol / self.cost_basis_sol * HUNDRED

    @property
    def traded_gross_cost_sol(self) -> Decimal:
        """Buy `gross_sol` allocated to the tokens that were sold."""
        return self.buy_gross_sol * self.sold_ratio

    @property
    def pnl_before_network_fee_sol(self) -> Decimal:
        """Return after Pump.fun fees but before Solana network fees."""
        if self.sell_count == 0 or self.is_unmatched:
            return ZERO
        return self.sell_net_sol * self.matched_sell_ratio - self.traded_gross_cost_sol

    @property
    def pnl_before_network_fee_pct(self) -> Decimal | None:
        if self.traded_gross_cost_sol <= 0:
            return None
        return (
            self.pnl_before_network_fee_sol / self.traded_gross_cost_sol * HUNDRED
        )

    @property
    def pump_fee_sol(self) -> Decimal:
        return self.buy_fee_sol + self.sell_fee_sol

    @property
    def tx_fee_sol(self) -> Decimal:
        return self.buy_tx_fee_sol + self.sell_tx_fee_sol

    @property
    def total_fee_sol(self) -> Decimal:
        return self.pump_fee_sol + self.tx_fee_sol

    def to_dict(self) -> dict[str, object]:
        return {
            "mint": self.mint,
            "buy_count": self.buy_count,
            "sell_count": self.sell_count,
            "tokens_bought": str(self.tokens_bought),
            "tokens_sold": str(self.tokens_sold),
            "unmatched_sell_tokens": str(self.unmatched_sell_tokens),
            "unmatched_sell_net_sol": str(self.unmatched_sell_net_sol),
            "open_tokens": str(self.open_tokens),
            "is_open": self.is_open,
            "is_unmatched": self.is_unmatched,
            "buy_gross_sol": str(self.buy_gross_sol),
            "sell_net_sol": str(self.sell_net_sol),
            "cost_basis_sol": str(self.cost_basis_sol),
            "proceeds_sol": str(self.proceeds_sol),
            "realized_pnl_sol": str(self.realized_pnl_sol),
            "realized_pnl_pct": (
                str(self.realized_pnl_pct)
                if self.realized_pnl_pct is not None
                else None
            ),
            "pnl_before_network_fee_sol": str(self.pnl_before_network_fee_sol),
            "pnl_before_network_fee_pct": (
                str(self.pnl_before_network_fee_pct)
                if self.pnl_before_network_fee_pct is not None
                else None
            ),
            "pump_fee_sol": str(self.pump_fee_sol),
            "tx_fee_sol": str(self.tx_fee_sol),
        }


@dataclass(frozen=True)
class WalletPerformance:
    mints: tuple[MintPerformance, ...] = ()

    @property
    def round_trips(self) -> tuple[MintPerformance, ...]:
        return tuple(
            mint
            for mint in self.mints
            if mint.sell_count > 0 and mint.buy_count > 0
        )

    @property
    def unmatched_sells(self) -> tuple[MintPerformance, ...]:
        return tuple(mint for mint in self.mints if mint.is_unmatched)

    @property
    def open_positions(self) -> tuple[MintPerformance, ...]:
        return tuple(mint for mint in self.mints if mint.is_open)

    @property
    def cost_basis_sol(self) -> Decimal:
        return sum((mint.cost_basis_sol for mint in self.round_trips), ZERO)

    @property
    def proceeds_sol(self) -> Decimal:
        return sum((mint.proceeds_sol for mint in self.round_trips), ZERO)

    @property
    def realized_pnl_sol(self) -> Decimal:
        return self.proceeds_sol - self.cost_basis_sol

    @property
    def realized_pnl_pct(self) -> Decimal | None:
        if self.cost_basis_sol <= 0:
            return None
        return self.realized_pnl_sol / self.cost_basis_sol * HUNDRED

    @property
    def traded_gross_cost_sol(self) -> Decimal:
        return sum((mint.traded_gross_cost_sol for mint in self.round_trips), ZERO)

    @property
    def pnl_before_network_fee_sol(self) -> Decimal:
        return sum(
            (mint.pnl_before_network_fee_sol for mint in self.round_trips), ZERO
        )

    @property
    def pnl_before_network_fee_pct(self) -> Decimal | None:
        if self.traded_gross_cost_sol <= 0:
            return None
        return (
            self.pnl_before_network_fee_sol / self.traded_gross_cost_sol * HUNDRED
        )

    @property
    def pump_fee_sol(self) -> Decimal:
        return sum((mint.pump_fee_sol for mint in self.mints), ZERO)

    @property
    def tx_fee_sol(self) -> Decimal:
        return sum((mint.tx_fee_sol for mint in self.mints), ZERO)

    @property
    def total_fee_sol(self) -> Decimal:
        return self.pump_fee_sol + self.tx_fee_sol

    @property
    def win_count(self) -> int:
        return sum(
            1 for mint in self.round_trips if mint.realized_pnl_sol > 0
        )

    @property
    def loss_count(self) -> int:
        return sum(
            1 for mint in self.round_trips if mint.realized_pnl_sol < 0
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "trade_count": sum(
                mint.buy_count + mint.sell_count for mint in self.mints
            ),
            "mint_count": len(self.mints),
            "round_trip_count": len(self.round_trips),
            "open_position_count": len(self.open_positions),
            "unmatched_sell_count": len(self.unmatched_sells),
            "win_count": self.win_count,
            "loss_count": self.loss_count,
            "cost_basis_sol": str(self.cost_basis_sol),
            "proceeds_sol": str(self.proceeds_sol),
            "realized_pnl_sol": str(self.realized_pnl_sol),
            "realized_pnl_pct": (
                str(self.realized_pnl_pct)
                if self.realized_pnl_pct is not None
                else None
            ),
            "pnl_before_network_fee_sol": str(self.pnl_before_network_fee_sol),
            "pnl_before_network_fee_pct": (
                str(self.pnl_before_network_fee_pct)
                if self.pnl_before_network_fee_pct is not None
                else None
            ),
            "pump_fee_sol": str(self.pump_fee_sol),
            "tx_fee_sol": str(self.tx_fee_sol),
            "mints": [mint.to_dict() for mint in self.mints],
        }


@dataclass
class _Accumulator:
    mint: str
    buy_count: int = 0
    sell_count: int = 0
    tokens_bought: Decimal = ZERO
    tokens_sold: Decimal = ZERO
    buy_gross_sol: Decimal = ZERO
    buy_fee_sol: Decimal = ZERO
    buy_tx_fee_sol: Decimal = ZERO
    sell_net_sol: Decimal = ZERO
    sell_fee_sol: Decimal = ZERO
    sell_tx_fee_sol: Decimal = ZERO

    def add(self, trade: Trade) -> None:
        tokens = abs(_decimal(trade.token_amount))
        if trade.side == "buy":
            self.buy_count += 1
            self.tokens_bought += tokens
            self.buy_gross_sol += buy_gross_sol(trade)
            self.buy_fee_sol += _decimal(trade.fee_sol)
            self.buy_tx_fee_sol += _decimal(trade.tx_fee_sol)
        elif trade.side == "sell":
            self.sell_count += 1
            self.tokens_sold += tokens
            self.sell_net_sol += sell_net_sol(trade)
            self.sell_fee_sol += _decimal(trade.fee_sol)
            self.sell_tx_fee_sol += _decimal(trade.tx_fee_sol)

    def freeze(self) -> MintPerformance:
        return MintPerformance(
            mint=self.mint,
            buy_count=self.buy_count,
            sell_count=self.sell_count,
            tokens_bought=self.tokens_bought,
            tokens_sold=self.tokens_sold,
            buy_gross_sol=self.buy_gross_sol,
            buy_fee_sol=self.buy_fee_sol,
            buy_tx_fee_sol=self.buy_tx_fee_sol,
            sell_net_sol=self.sell_net_sol,
            sell_fee_sol=self.sell_fee_sol,
            sell_tx_fee_sol=self.sell_tx_fee_sol,
        )


def summarize_trades(trades: list[Trade]) -> WalletPerformance:
    """Aggregate trades by mint and compute all-in realized performance."""
    buckets: dict[str, _Accumulator] = {}
    for trade in trades:
        accumulator = buckets.get(trade.mint)
        if accumulator is None:
            accumulator = _Accumulator(mint=trade.mint)
            buckets[trade.mint] = accumulator
        accumulator.add(trade)

    mints = tuple(
        sorted(
            (accumulator.freeze() for accumulator in buckets.values()),
            key=lambda mint: (mint.realized_pnl_sol, mint.mint),
            reverse=True,
        )
    )
    return WalletPerformance(mints=mints)


def load_performance(
    database_path: str,
    wallet: str | None = None,
    *,
    read_only: bool = False,
) -> WalletPerformance:
    repository = TradeRepository(database_path, read_only=read_only)
    return summarize_trades(repository.get_trades(wallet))


def _format_sol(value: Decimal) -> str:
    return f"{value:.9f}"


def _format_pct(value: Decimal | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}%"


def format_report(performance: WalletPerformance) -> str:
    lines: list[str] = []
    trade_count = sum(mint.buy_count + mint.sell_count for mint in performance.mints)
    lines.append(
        f"Wallet performance: {trade_count} trades across "
        f"{len(performance.mints)} mints"
    )
    lines.append(
        f"  round trips: {len(performance.round_trips)} "
        f"({performance.win_count} win / {performance.loss_count} loss)"
    )
    lines.append(f"  open positions: {len(performance.open_positions)}")
    if performance.unmatched_sells:
        lines.append(
            f"  unmatched sells: {len(performance.unmatched_sells)} "
            "(no recorded buy; excluded from PnL)"
        )
    unmatched_tokens = sum(
        (mint.unmatched_sell_tokens for mint in performance.mints), ZERO
    )
    if unmatched_tokens > ZERO:
        lines.append(
            f"  unmatched sell tokens: {unmatched_tokens} "
            "(proceeds excluded from PnL)"
        )
    lines.append(
        f"  cost basis (all-in): {_format_sol(performance.cost_basis_sol)} SOL"
    )
    lines.append(f"  proceeds (after fees): {_format_sol(performance.proceeds_sol)} SOL")
    lines.append(
        f"  realized PnL: {_format_sol(performance.realized_pnl_sol)} SOL "
        f"({_format_pct(performance.realized_pnl_pct)}) all-in"
    )
    lines.append(
        f"  before network fees: "
        f"{_format_sol(performance.pnl_before_network_fee_sol)} SOL "
        f"({_format_pct(performance.pnl_before_network_fee_pct)})"
    )
    lines.append(
        f"  fees: pump {_format_sol(performance.pump_fee_sol)} SOL + "
        f"network {_format_sol(performance.tx_fee_sol)} SOL"
    )

    if performance.mints:
        lines.append("")
        lines.append("Per mint:")
        for mint in performance.mints:
            open_label = (
                f" open={_format_sol(mint.open_tokens)} tokens"
                if mint.is_open
                else ""
            )
            if mint.is_unmatched:
                pnl = "unmatched"
            elif mint.sell_count > 0:
                pnl = _format_pct(mint.realized_pnl_pct)
            else:
                pnl = "open"
            lines.append(
                f"  {mint.mint} buys={mint.buy_count} sells={mint.sell_count}"
                f"{open_label}"
            )
            if mint.is_unmatched:
                lines.append(
                    f"    proceeds (uncosted)={_format_sol(mint.proceeds_sol)} "
                    "SOL"
                )
            elif mint.sell_count > 0:
                lines.append(
                    f"    cost={_format_sol(mint.cost_basis_sol)} "
                    f"proceeds={_format_sol(mint.proceeds_sol)} "
                    f"pnl={_format_sol(mint.realized_pnl_sol)} SOL {pnl}"
                )
                lines.append(
                    f"    before network fees="
                    f"{_format_sol(mint.pnl_before_network_fee_sol)} SOL "
                    f"{_format_pct(mint.pnl_before_network_fee_pct)}"
                )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Report all-in wallet trading performance in SOL."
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

    performance = load_performance(args.database, args.wallet)
    if args.as_json:
        print(json.dumps(performance.to_dict(), indent=2))
    else:
        print(format_report(performance))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
