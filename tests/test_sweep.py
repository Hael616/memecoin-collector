import json
from datetime import datetime, timezone
from decimal import Decimal

from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.strategy.backtest import (
    BacktestConfig,
    load_backtest_data,
    run_backtest,
    simulate_entries,
)
from app.strategy.sweep import (
    SweepGrid,
    _row_sort_key,
    main,
    run_sweep,
    walk_forward_splits,
)

ENTRY_TS = 1_710_000_000
PRICE_PATHS = [
    [0.012, 0.016],
    [0.008, 0.007],
    [0.011, 0.012],
    [0.012, 0.016],
    [0.009, 0.008],
]


def seed_prices(path: str, price_paths: list[list[float]]) -> None:
    repository = TradeRepository(path)
    for index, prices in enumerate(price_paths):
        timestamp = ENTRY_TS + index * 1000
        trade = Trade(
            signature=f"sig-{index}",
            timestamp=timestamp,
            wallet="wallet",
            side="buy",
            mint=f"mint-{index}",
            sol_amount=Decimal("0.99"),
            token_amount=Decimal("99"),
            gross_sol=Decimal("1.0"),
            fee_sol=Decimal("0.01"),
            net_sol=Decimal("0.99"),
            tx_fee_sol=Decimal("0.000005"),
        )
        repository.save_trade(trade)
        entry = EntrySnapshot.from_trade(
            trade,
            observed_at=datetime.fromtimestamp(
                timestamp + 1, tz=timezone.utc
            ),
            onchain_state={
                "market_cap_sol": Decimal("100"),
                "liquidity_sol": Decimal("20"),
            },
        )
        repository.save_entry_snapshot(entry)
        for step, price in enumerate(prices, start=1):
            repository.save_observation_snapshot(
                ObservationSnapshot(
                    entry_snapshot_id=entry.entry_key,
                    wallet_address="wallet",
                    token_mint=f"mint-{index}",
                    observed_at=datetime.fromtimestamp(
                        timestamp + step * 10, tz=timezone.utc
                    ),
                    target_at=datetime.fromtimestamp(
                        timestamp + step * 10, tz=timezone.utc
                    ),
                    elapsed_seconds=step * 10,
                    price_sol=Decimal(str(price)),
                    source="onchain",
                )
            )


def small_grid() -> SweepGrid:
    return SweepGrid(
        take_profit_pct=(Decimal("50"),),
        stop_loss_pct=(Decimal("25"),),
        max_holding_seconds=(60,),
        fee_bps=(Decimal("0"), Decimal("100")),
        slippage_bps=(Decimal("0"), Decimal("50")),
    )


def test_walk_forward_splits_are_time_ordered_and_disjoint(tmp_path):
    database = str(tmp_path / "collector.db")
    seed_prices(database, PRICE_PATHS)
    entries, _observations, _labels = load_backtest_data(
        database, wallet="wallet"
    )

    splits = walk_forward_splits(entries, folds=3)

    assert len(splits) == 3
    assert [len(train) for train, _test in splits] == [1, 2, 3]
    assert [len(test) for _train, test in splits] == [1, 1, 2]
    for train, test in splits:
        assert train[-1].transaction_time < test[0].transaction_time
        assert {e.entry_key for e in train}.isdisjoint(
            {e.entry_key for e in test}
        )
    assert walk_forward_splits(entries[:1], folds=3) == []
    assert walk_forward_splits(entries, folds=0) == []


def test_single_run_backtest_matches_simulate_entries(tmp_path):
    database = str(tmp_path / "collector.db")
    seed_prices(database, PRICE_PATHS)
    entries, observations, labels = load_backtest_data(
        database, wallet="wallet"
    )
    config = BacktestConfig()

    primitive = run_backtest(database, wallet="wallet", config=config)
    via_loaded = simulate_entries(entries, observations, labels, config)

    assert primitive.to_dict() == via_loaded.to_dict()


def test_sweep_is_deterministic_and_reports_counts(tmp_path):
    database = str(tmp_path / "collector.db")
    seed_prices(database, PRICE_PATHS)

    first = run_sweep(
        database, wallet="wallet", grid=small_grid(), folds=2
    )
    second = run_sweep(
        database, wallet="wallet", grid=small_grid(), folds=2
    )

    assert first.to_dict() == second.to_dict()
    assert first.configs_count == 4
    assert first.entries_total == 5
    assert len(first.rows) == 4
    for row in first.rows:
        assert row.metrics.entries == 5
        assert row.metrics.trades == row.metrics.closed + row.metrics.open
    # Rows are sorted by best total PnL first.
    assert first.rows == tuple(sorted(first.rows, key=_row_sort_key))

    sensitivity = {item.factor: item for item in first.sensitivity}
    assert "fee_bps" in sensitivity
    assert "slippage_bps" in sensitivity
    assert "take_profit_pct" not in sensitivity
    fee_buckets = {
        item.value: item
        for item in first.sensitivity
        if item.factor == "fee_bps"
    }
    assert fee_buckets["0"].configs == 2
    assert fee_buckets["0"].entries == 5
    assert fee_buckets["0"].mean_realized_pnl_sol >= (
        fee_buckets["100"].mean_realized_pnl_sol
    )
    slip_buckets = {
        item.value: item
        for item in first.sensitivity
        if item.factor == "slippage_bps"
    }
    assert slip_buckets["0"].mean_realized_pnl_sol >= (
        slip_buckets["50"].mean_realized_pnl_sol
    )

    assert [(fold.train_entries, fold.test_entries) for fold in first.folds] == [
        (1, 1),
        (2, 3),
    ]
    for fold in first.folds:
        assert fold.train.entries == fold.train_entries
        assert fold.test.entries == fold.test_entries
        assert fold.selected_config.fee_bps == Decimal("0")
        assert fold.selected_config.slippage_bps == Decimal("0")


def test_sweep_handles_small_sample_and_disabled_folds(tmp_path):
    database = str(tmp_path / "collector.db")
    seed_prices(database, [PRICE_PATHS[0]])

    one_entry = run_sweep(
        database, wallet="wallet", grid=small_grid(), folds=3
    )
    assert one_entry.entries_total == 1
    assert len(one_entry.rows) == 4
    assert one_entry.folds == ()
    assert one_entry.folds_requested == 3

    disabled = run_sweep(
        database, wallet="wallet", grid=small_grid(), folds=0
    )
    assert disabled.folds == ()
    assert disabled.folds_requested == 0


def test_sweep_cli_emits_json(tmp_path, capsys):
    database = str(tmp_path / "collector.db")
    seed_prices(database, PRICE_PATHS)

    exit_code = main(
        [
            "--database",
            database,
            "--wallet",
            "wallet",
            "--take-profit-grid",
            "50",
            "--stop-loss-grid",
            "25",
            "--max-holding-grid",
            "60",
            "--fee-bps-grid",
            "0",
            "--slippage-bps-grid",
            "0",
            "--folds",
            "0",
            "--json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["configs"] == 1
    assert payload["entries"] == 5
    assert payload["rows"][0]["entries"] == 5
