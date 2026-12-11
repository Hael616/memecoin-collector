from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.strategy.backtest import BacktestConfig, run_backtest

ENTRY_TS = 1_710_000_000


def buy_trade(signature: str = "sig", mint: str = "mint") -> Trade:
    return Trade(
        signature=signature,
        timestamp=ENTRY_TS,
        wallet="wallet",
        side="buy",
        mint=mint,
        sol_amount=Decimal("0.99"),
        token_amount=Decimal("99"),
        gross_sol=Decimal("1.0"),
        fee_sol=Decimal("0.01"),
        net_sol=Decimal("0.99"),
        tx_fee_sol=Decimal("0.000005"),
    )


def entry_for(
    trade: Trade,
    *,
    market_cap: Decimal = Decimal("100"),
    liquidity: Decimal = Decimal("20"),
) -> EntrySnapshot:
    return EntrySnapshot.from_trade(
        trade,
        observed_at=datetime.fromtimestamp(ENTRY_TS + 1, tz=timezone.utc),
        onchain_state={
            "market_cap_sol": market_cap,
            "liquidity_sol": liquidity,
        },
    )


def observation(
    entry: EntrySnapshot,
    elapsed: int,
    price: float,
    *,
    complete: bool = False,
) -> ObservationSnapshot:
    return ObservationSnapshot(
        entry_snapshot_id=entry.transaction_signature,
        wallet_address=entry.wallet_address,
        token_mint=entry.token_mint,
        observed_at=datetime.fromtimestamp(
            ENTRY_TS + elapsed, tz=timezone.utc
        ),
        target_at=datetime.fromtimestamp(ENTRY_TS + elapsed, tz=timezone.utc),
        elapsed_seconds=elapsed,
        price_sol=Decimal(str(price)),
        bonding_curve_complete=complete,
        source="onchain",
    )


def seed(path: str, prices: list[float], **entry_kwargs) -> EntrySnapshot:
    repository = TradeRepository(path)
    trade = buy_trade()
    repository.save_trade(trade)
    entry = entry_for(trade, **entry_kwargs)
    repository.save_entry_snapshot(entry)
    for index, price in enumerate(prices, start=1):
        repository.save_observation_snapshot(
            observation(entry, elapsed=index * 10, price=price)
        )
    return entry


def test_take_profit_closes_with_fees_and_slippage(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.012, 0.016])

    report = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(
            position_sol=Decimal("1"),
            fee_bps=Decimal("100"),
            slippage_bps=Decimal("50"),
            network_fee_sol=Decimal("0.000005"),
            take_profit_pct=Decimal("50"),
            stop_loss_pct=Decimal("25"),
            max_holding_seconds=180,
        ),
    )

    assert len(report.trades) == 1
    trade = report.trades[0]
    assert trade.status == "closed"
    assert trade.exit_reason == "take_profit"
    assert trade.holding_seconds == 20
    assert trade.entry_price_sol == Decimal("0.01005")
    assert trade.exit_price_sol == pytest.approx(Decimal("0.01592"))
    assert trade.pnl_sol is not None and trade.pnl_sol > 0
    assert trade.return_pct is not None
    assert float(trade.return_pct) == pytest.approx(
        float(trade.pnl_sol) * 100, rel=1e-9
    )
    assert report.win_rate_pct == Decimal("100")
    assert report.realized_pnl_sol == trade.pnl_sol
    assert report.roi_pct is not None and report.roi_pct > 0


def test_stop_loss_closes_at_the_first_breach(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.007, 0.006])

    report = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(
            take_profit_pct=Decimal("50"),
            stop_loss_pct=Decimal("25"),
            max_holding_seconds=180,
        ),
    )

    trade = report.trades[0]
    assert trade.status == "closed"
    assert trade.exit_reason == "stop_loss"
    assert trade.holding_seconds == 10
    assert trade.pnl_sol is not None and trade.pnl_sol < 0
    assert report.losses == 1
    assert report.realized_pnl_sol < 0


def test_time_exit_uses_the_max_holding_checkpoint(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.011, 0.012, 0.02])

    report = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(
            take_profit_pct=Decimal("50"),
            stop_loss_pct=Decimal("25"),
            max_holding_seconds=20,
        ),
    )

    trade = report.trades[0]
    assert trade.status == "closed"
    assert trade.exit_reason == "time"
    assert trade.holding_seconds == 20


def test_untriggered_trade_stays_open_at_window_end(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.011, 0.012])

    report = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(
            take_profit_pct=Decimal("100"),
            stop_loss_pct=Decimal("50"),
            max_holding_seconds=180,
        ),
    )

    trade = report.trades[0]
    assert trade.status == "open"
    assert trade.exit_reason == "window_end"
    assert report.realized_pnl_sol == Decimal("0")
    assert report.unrealized_pnl_sol == trade.pnl_sol
    assert report.closed_trades == ()
    assert report.win_rate_pct is None


def test_market_cap_filter_skips_entries(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.012], market_cap=Decimal("10"))

    report = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(min_market_cap_sol=Decimal("50")),
    )

    assert report.trades == ()
    assert report.skipped_filters == 1
    assert report.entries == 1


def test_graduation_filter_uses_latest_observation(tmp_path):
    database = str(tmp_path / "collector.db")
    entry = seed(database, [0.012])
    repository = TradeRepository(database)
    repository.save_observation_snapshot(
        observation(entry, elapsed=20, price=0.013, complete=True)
    )

    graduated = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(require_graduated=True),
    )
    not_graduated = run_backtest(
        database,
        wallet="wallet",
        config=BacktestConfig(require_graduated=False),
    )

    assert len(graduated.trades) == 1
    assert not_graduated.trades == ()
    assert not_graduated.skipped_filters == 1


def test_unpriced_and_no_checkpoint_entries_are_counted_not_guessed(tmp_path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)

    unpriced = EntrySnapshot(
        wallet_address="wallet",
        token_mint="mint-unpriced",
        transaction_signature="sig-unpriced",
        slot=None,
        transaction_time=datetime.fromtimestamp(ENTRY_TS, tz=timezone.utc),
        observed_at=datetime.fromtimestamp(ENTRY_TS + 1, tz=timezone.utc),
        snapshot_created_at=datetime.fromtimestamp(ENTRY_TS + 1, tz=timezone.utc),
        detection_latency_ms=1000.0,
        sol_spent=Decimal("1"),
        token_amount=Decimal("0"),
    )
    no_checkpoints = entry_for(
        buy_trade(signature="sig-empty", mint="mint-empty")
    )
    repository.save_entry_snapshot(unpriced)
    repository.save_entry_snapshot(no_checkpoints)

    report = run_backtest(database, wallet="wallet")

    assert report.trades == ()
    assert report.skipped_unpriced == 1
    assert report.skipped_no_checkpoints == 1


def test_json_report_has_config_and_per_trade_sections(tmp_path):
    database = str(tmp_path / "collector.db")
    seed(database, [0.012, 0.016])
    report = run_backtest(database, wallet="wallet")
    payload = report.to_dict()

    assert payload["config"]["fee_bps"] == "100"
    assert payload["trades"] == 1
    assert payload["per_trade"][0]["exit_reason"] == "take_profit"
    assert payload["exit_reasons"]["take_profit"] == 1
