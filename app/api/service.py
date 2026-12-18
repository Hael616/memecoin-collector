"""Read-only report service backing the HTTP API and dashboard.

Every method opens the collector database through the SQLite read-only URI
path, so requests cannot create, migrate, or write collection data. Wallets are
addressed and returned only by their stable `wallet_1...N` labels.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from app.analytics.intelligence import build_intelligence
from app.analytics.positions import reconstruct_positions, report_to_dict
from app.analytics.wallet_stats import load_performance as load_wallet_performance
from app.analytics.wallet_table import build_rows
from app.config import (
    SIGNATURE_BACKFILL_LIMIT,
    SIGNATURE_BACKFILL_MAX_PER_CYCLE,
    SIGNATURE_BACKFILL_SECONDS,
)
from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.observation.performance import load_performance as load_post_performance
from app.strategy.backtest import (
    BacktestConfig,
    simulate_entries,
)


class ApiError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class NotFoundError(ApiError):
    status = 404
    code = "not_found"


class BadRequestError(ApiError):
    status = 400
    code = "bad_request"


def _labels(wallets: Sequence[str]) -> dict[str, str]:
    return {wallet: f"wallet_{index}" for index, wallet in enumerate(wallets, 1)}


def _parse_query_decimal(
    params: Mapping[str, str],
    name: str,
    *,
    default: Decimal | None,
    optional: bool = False,
    allow_zero: bool = True,
) -> Decimal | None:
    if name not in params:
        return default
    raw = params[name].strip()
    if optional and (not raw or raw.lower() in {"none", "null", "off"}):
        return None
    if not raw:
        raise BadRequestError(f"Invalid {name}")
    try:
        value = Decimal(raw)
    except InvalidOperation as error:
        raise BadRequestError(f"Invalid {name}") from error
    if not value.is_finite():
        raise BadRequestError(f"Invalid {name}")
    if allow_zero:
        if value < 0:
            raise BadRequestError(f"Invalid {name}")
    elif value <= 0:
        raise BadRequestError(f"Invalid {name}")
    return value


def _parse_query_int(
    params: Mapping[str, str],
    name: str,
    *,
    default: int | None,
    optional: bool = False,
) -> int | None:
    if name not in params:
        return default
    raw = params[name].strip()
    if optional and (not raw or raw.lower() in {"none", "null", "off"}):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError) as error:
        raise BadRequestError(f"Invalid {name}") from error
    if value <= 0:
        raise BadRequestError(f"Invalid {name}")
    return value


def _parse_query_bool(
    params: Mapping[str, str], name: str, *, default: bool | None
) -> bool | None:
    if name not in params:
        return default
    raw = params[name].strip().lower()
    if raw in {"yes", "true", "1", "on"}:
        return True
    if raw in {"no", "false", "0", "off", ""}:
        return False
    if raw in {"any", "none"}:
        return None
    raise BadRequestError(f"Invalid {name}")


def build_backtest_config(params: Mapping[str, str]) -> BacktestConfig:
    """Build a BacktestConfig from HTTP query parameters."""
    defaults = BacktestConfig()
    position_sol = _parse_query_decimal(
        params,
        "position_sol",
        default=defaults.position_sol,
        allow_zero=False,
    )
    fee_bps = _parse_query_decimal(
        params, "fee_bps", default=defaults.fee_bps
    )
    slippage_bps = _parse_query_decimal(
        params, "slippage_bps", default=defaults.slippage_bps
    )
    network_fee_sol = _parse_query_decimal(
        params,
        "network_fee_sol",
        default=defaults.network_fee_sol,
    )
    return BacktestConfig(
        position_sol=(
            position_sol
            if position_sol is not None
            else defaults.position_sol
        ),
        fee_bps=(
            fee_bps if fee_bps is not None else defaults.fee_bps
        ),
        slippage_bps=(
            slippage_bps
            if slippage_bps is not None
            else defaults.slippage_bps
        ),
        network_fee_sol=(
            network_fee_sol
            if network_fee_sol is not None
            else defaults.network_fee_sol
        ),
        take_profit_pct=_parse_query_decimal(
            params,
            "take_profit_pct",
            default=defaults.take_profit_pct,
            optional=True,
            allow_zero=False,
        ),
        stop_loss_pct=_parse_query_decimal(
            params,
            "stop_loss_pct",
            default=defaults.stop_loss_pct,
            optional=True,
            allow_zero=False,
        ),
        max_holding_seconds=_parse_query_int(
            params,
            "max_holding_seconds",
            default=defaults.max_holding_seconds,
            optional=True,
        ),
        min_market_cap_sol=_parse_query_decimal(
            params,
            "min_market_cap_sol",
            default=defaults.min_market_cap_sol,
            optional=True,
        ),
        max_market_cap_sol=_parse_query_decimal(
            params,
            "max_market_cap_sol",
            default=defaults.max_market_cap_sol,
            optional=True,
        ),
        min_liquidity_sol=_parse_query_decimal(
            params,
            "min_liquidity_sol",
            default=defaults.min_liquidity_sol,
            optional=True,
        ),
        max_liquidity_sol=_parse_query_decimal(
            params,
            "max_liquidity_sol",
            default=defaults.max_liquidity_sol,
            optional=True,
        ),
        require_graduated=_parse_query_bool(
            params, "require_graduated", default=defaults.require_graduated
        ),
    )


class ReportService:
    def __init__(self, database_path: str):
        self.database_path = database_path
        if not Path(database_path).exists():
            raise FileNotFoundError(f"Database not found: {database_path}")

    def health(self) -> dict[str, str]:
        with get_connection(self.database_path, read_only=True) as connection:
            connection.execute("SELECT 1").fetchone()
        return {"status": "ok"}

    def _wallets(self) -> tuple[str, ...]:
        repository = TradeRepository(self.database_path, read_only=True)
        wallets = {trade.wallet for trade in repository.get_trades()}
        wallets.update(
            entry.wallet_address
            for entry in repository.get_entry_snapshots()
        )
        return tuple(sorted(wallet for wallet in wallets if wallet))

    def _labels_and_reverse(
        self,
    ) -> tuple[tuple[str, ...], dict[str, str], dict[str, str]]:
        wallets = self._wallets()
        labels = _labels(wallets)
        reverse = {label: wallet for wallet, label in labels.items()}
        return wallets, labels, reverse

    def _resolve_label(self, label: str) -> str:
        _wallets, _labels_map, reverse = self._labels_and_reverse()
        wallet = reverse.get(label)
        if wallet is None:
            raise NotFoundError("Wallet label not found")
        return wallet

    def wallet_labels(self) -> list[str]:
        wallets = self._wallets()
        return [label for label in _labels(wallets).values()]

    def wallet_directory(self) -> dict[str, Any]:
        """Return labels plus their public wallet addresses for the dashboard."""
        wallets = self._wallets()
        labels = _labels(wallets)
        return {
            "wallets": list(labels.values()),
            "addresses": {
                label: wallet for wallet, label in labels.items()
            },
        }

    def wallet_table(self) -> list[dict[str, Any]]:
        wallets = self._wallets()
        rows = build_rows(self.database_path, wallets, read_only=True)
        return [row.to_dict() for row in rows]

    def performance(self, label: str) -> dict[str, Any]:
        wallet = self._resolve_label(label)
        performance = load_wallet_performance(
            self.database_path, wallet, read_only=True
        )
        return {"wallet": label, **performance.to_dict()}

    def intelligence(self, label: str) -> dict[str, Any]:
        wallet = self._resolve_label(label)
        return build_intelligence(
            self.database_path,
            wallet,
            label=label,
            read_only=True,
        ).to_dict()

    def positions(self, label: str | None = None) -> dict[str, Any]:
        wallets, labels, reverse = self._labels_and_reverse()
        wallet = None
        if label:
            wallet = reverse.get(label)
            if wallet is None:
                raise NotFoundError("Wallet label not found")
        report = reconstruct_positions(
            self.database_path, wallet, read_only=True
        )
        payload = report_to_dict(report, wallets)
        if label:
            payload["wallet"] = label
        return payload

    def post_entry(self, label: str | None = None) -> dict[str, Any]:
        wallet = None
        if label:
            wallet = self._resolve_label(label)
        report = load_post_performance(
            self.database_path, wallet, read_only=True
        )
        payload = report.to_dict()
        if label:
            payload["wallet"] = label
        return payload

    def backfill(self, label: str | None = None) -> dict[str, Any]:
        wallets, labels, reverse = self._labels_and_reverse()
        wallet = None
        if label:
            wallet = reverse.get(label)
            if wallet is None:
                raise NotFoundError("Wallet label not found")

        repository = TradeRepository(self.database_path, read_only=True)
        try:
            cycles = repository.get_backfill_cycles(limit=30)
        except sqlite3.OperationalError:
            cycles = []
        trades = repository.get_trades(wallet)
        backfilled = [
            trade
            for trade in trades
            if (trade.latency_ms or {}).get("ingest_mode") == "backfill"
        ]
        backfilled.sort(
            key=lambda trade: (trade.timestamp or 0, trade.signature),
            reverse=True,
        )
        by_wallet: dict[str, int] = defaultdict(int)
        for trade in backfilled:
            by_wallet[labels.get(trade.wallet, "wallet_other")] += 1
        recent = [
            {
                "wallet": labels.get(trade.wallet, "wallet_other"),
                "signature": trade.signature,
                "mint": trade.mint,
                "side": trade.side,
                "program": trade.program,
                "timestamp": trade.timestamp,
                "timestamp_human": trade.timestamp_human,
                "sol_amount": str(trade.sol_amount),
                "token_amount": str(trade.token_amount),
            }
            for trade in backfilled[:25]
        ]
        return {
            "wallet": label or "all",
            "settings": {
                "backfill_seconds": SIGNATURE_BACKFILL_SECONDS,
                "backfill_limit": SIGNATURE_BACKFILL_LIMIT,
                "max_per_cycle": SIGNATURE_BACKFILL_MAX_PER_CYCLE,
                "periodic_enabled": SIGNATURE_BACKFILL_SECONDS > 0,
                "initial_pass_when_periodic_off": True,
            },
            "cycles": cycles,
            "backfilled_trades": {
                "total": len(backfilled),
                "by_wallet": [
                    {"wallet": wallet_label, "trades": count}
                    for wallet_label, count in sorted(by_wallet.items())
                ],
                "recent": recent,
            },
        }

    def backtest(
        self,
        label: str | None = None,
        *,
        config: BacktestConfig | None = None,
    ) -> dict[str, Any]:
        wallets, labels, reverse = self._labels_and_reverse()
        if label:
            wallet = reverse.get(label)
            if wallet is None:
                raise NotFoundError("Wallet label not found")
            selected = (wallet,)
        else:
            selected = wallets

        repository = TradeRepository(self.database_path, read_only=True)
        entries = []
        observations_by_entry: dict[str, list[Any]] = defaultdict(list)
        for watched in selected:
            entries.extend(repository.get_entry_snapshots(watched))
            for observation in repository.get_observation_snapshots(
                wallet=watched
            ):
                observations_by_entry[observation.entry_snapshot_id].append(
                    observation
                )
        report = simulate_entries(
            entries,
            dict(observations_by_entry),
            labels,
            config or BacktestConfig(),
        )
        return report.to_dict()
