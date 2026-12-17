import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.observation.performance import (
    entry_basis_price,
    format_report,
    load_performance,
)

ENTRY_TIME = datetime(2024, 3, 9, 16, 0, tzinfo=timezone.utc)


def make_entry(
    repository: TradeRepository,
    *,
    signature: str = "entry-1",
    mint: str = "mint-1",
    gross_sol: float | None = 1.0,
    sol_spent: float = 0.99,
    token_amount: float = 1.0,
    timestamp: int = 1_710_000_000,
    program: str = "pump.fun",
) -> EntrySnapshot:
    trade = Trade(
        signature=signature,
        timestamp=timestamp,
        wallet="wallet",
        side="buy",
        mint=mint,
        sol_amount=sol_spent,
        token_amount=token_amount,
        program=program,
        gross_sol=gross_sol,
        fee_sol=(gross_sol - sol_spent) if gross_sol is not None else None,
        net_sol=sol_spent,
        tx_fee_sol=0.000045,
    )
    repository.save_trade(trade)
    entry = EntrySnapshot.from_trade(
        trade,
        observed_at=ENTRY_TIME + timedelta(seconds=1),
    )
    repository.save_entry_snapshot(entry)
    return entry


def add_checkpoint(
    repository: TradeRepository,
    entry: EntrySnapshot,
    elapsed_seconds: int,
    price: float | None,
    *,
    late_seconds: float = 0.0,
) -> None:
    target = ENTRY_TIME + timedelta(seconds=elapsed_seconds)
    repository.save_observation_snapshot(
        ObservationSnapshot(
            entry_snapshot_id=entry.entry_key,
            wallet_address=entry.wallet_address,
            token_mint=entry.token_mint,
            observed_at=target + timedelta(seconds=late_seconds),
            target_at=target,
            elapsed_seconds=elapsed_seconds,
            price_sol=Decimal(str(price)) if price is not None else None,
            source="solana",
        )
    )


def add_sell(
    repository: TradeRepository,
    *,
    mint: str = "mint-1",
    elapsed_seconds: int = 10,
    signature: str = "sell-1",
) -> None:
    repository.save_trade(
        Trade(
            signature=signature,
            timestamp=int(ENTRY_TIME.timestamp()) + elapsed_seconds,
            wallet="wallet",
            side="sell",
            mint=mint,
            sol_amount=0.5,
            token_amount=-0.5,
        )
    )


def build_report(
    tmp_path: Path,
    prices: list[tuple[int, float | None]],
    *,
    intervals: tuple[int, ...] = (10, 20, 30),
):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository)
    for elapsed, price in prices:
        add_checkpoint(repository, entry, elapsed, price)
    return load_performance(database, "wallet", intervals=intervals)


def test_rising_path_metrics(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository)
    for elapsed, price in ((10, 1.1), (20, 1.2), (30, 1.15)):
        add_checkpoint(repository, entry, elapsed, price)

    report = load_performance(database, "wallet", intervals=(10, 20, 30))
    performance = report.entries[0]

    assert [point.return_pct for point in performance.checkpoints] == [
        Decimal("10.0"),
        Decimal("20.0"),
        Decimal("15.0"),
    ]
    assert performance.final_return_pct == Decimal("15.0")
    assert performance.max_return_pct == Decimal("20.0")
    assert performance.min_return_pct == Decimal("10.0")
    assert performance.time_to_peak_seconds == 20
    assert performance.max_drawdown_pct == Decimal("-5.0")
    assert performance.window_complete is True
    assert performance.coverage_pct == Decimal("100")
    assert performance.exit_elapsed_seconds is None
    assert performance.exited_before_window is False
    assert report.win_rate_pct == Decimal("100")
    assert report.reached_positive_pct == Decimal("100")


def test_falling_path_metrics(tmp_path: Path):
    report = build_report(tmp_path, [(10, 0.9), (20, 0.8), (30, 0.85)])
    performance = report.entries[0]

    assert performance.final_return_pct == Decimal("-15.0")
    assert performance.max_return_pct == Decimal("-10.0")
    assert performance.min_return_pct == Decimal("-20.0")
    assert performance.time_to_peak_seconds == 10
    assert performance.max_drawdown_pct == Decimal("-10.0")
    assert report.win_rate_pct == Decimal("0")
    assert report.reached_positive_pct == Decimal("0")


def test_noisy_path_drawdown(tmp_path: Path):
    report = build_report(tmp_path, [(10, 1.05), (20, 0.95), (30, 1.10)])
    performance = report.entries[0]

    assert performance.final_return_pct == Decimal("10.0")
    assert performance.max_return_pct == Decimal("10.0")
    assert performance.min_return_pct == Decimal("-5.0")
    assert performance.max_drawdown_pct == Decimal("-10.0")


def test_missing_price_is_observed_but_not_priced(tmp_path: Path):
    report = build_report(tmp_path, [(10, 1.1), (20, None), (30, 1.2)])
    performance = report.entries[0]

    assert performance.observed_checkpoints == 3
    assert performance.priced_checkpoints == 2
    assert performance.window_complete is True
    assert performance.final_return_pct == Decimal("20.0")
    assert [point.elapsed_seconds for point in performance.checkpoints] == [10, 30]


def test_unpriced_entry_is_excluded_from_return_aggregates(tmp_path: Path):
    report = build_report(tmp_path, [(10, None), (20, None), (30, None)])

    assert len(report.unpriced_entries) == 1
    assert report.no_checkpoint_entries == ()
    assert report.priced_entries == ()
    assert report.mean_final_return_pct is None
    assert report.win_rate_pct is None
    assert "unpriced" in format_report(report)


def test_partial_window_reports_coverage(tmp_path: Path):
    report = build_report(tmp_path, [(10, 1.1), (20, 1.2)])
    performance = report.entries[0]

    assert performance.window_complete is False
    assert performance.observed_checkpoints == 2
    assert float(performance.coverage_pct) == pytest.approx(66.6667, abs=1e-3)
    assert "complete=False" in format_report(report)


def test_entry_basis_falls_back_to_curve_fill(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    entry = make_entry(repository, gross_sol=None, sol_spent=0.99)

    assert entry_basis_price(entry) == Decimal("0.99")


def test_multiple_entries_aggregate(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    winner = make_entry(repository, signature="win", mint="mint-a")
    loser = make_entry(repository, signature="loss", mint="mint-b")
    add_checkpoint(repository, winner, 10, 1.1)
    add_checkpoint(repository, loser, 10, 0.95)

    report = load_performance(database, "wallet", intervals=(10,))

    assert report.win_rate_pct == Decimal("50")
    assert report.mean_final_return_pct == Decimal("2.5")
    assert report.mint_count == 2


def test_duration_limits_expected_checkpoints(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository)
    add_checkpoint(repository, entry, 10, 1.1)
    add_checkpoint(repository, entry, 20, 1.2)
    trade = repository.get_trades("wallet")[0]
    repository.start_observation(trade, 20)

    report = load_performance(database, "wallet")
    performance = report.entries[0]

    assert performance.expected_checkpoints == 2
    assert performance.window_complete is True
    assert performance.coverage_pct == Decimal("100")


def test_repository_round_trips_snapshots(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository)
    add_checkpoint(repository, entry, 10, 1.1, late_seconds=0.25)

    entries = repository.get_entry_snapshots("wallet")
    observations = repository.get_observation_snapshots(wallet="wallet")

    assert len(entries) == 1
    assert entries[0].transaction_signature == "entry-1"
    assert entries[0].token_price_sol_at_entry_gross == Decimal("1.0")
    assert len(observations) == 1
    assert observations[0].elapsed_seconds == 10
    assert observations[0].price_sol == Decimal("1.1")
    assert observations[0].target_at == ENTRY_TIME + timedelta(seconds=10)


def test_entry_without_observation_window_is_marked_not_started(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    make_entry(repository)

    report = load_performance(database, "wallet", intervals=(10, 20, 30))
    performance = report.entries[0]

    assert performance.window_started is False
    assert performance.expected_checkpoints == 0
    assert performance.coverage_pct is None
    assert performance.window_complete is False
    assert "no observation window" in format_report(report)


def test_window_with_no_checkpoints_is_not_called_unpriced(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    make_entry(repository)
    trade = repository.get_trades("wallet")[0]
    repository.start_observation(trade, 30)

    report = load_performance(database, "wallet", intervals=(10, 20, 30))
    performance = report.entries[0]

    assert performance.window_started is True
    assert performance.observed_checkpoints == 0
    assert performance.is_priced is False
    assert len(report.no_checkpoint_entries) == 1
    assert report.unpriced_entries == ()
    assert "no checkpoints captured" in format_report(report)


def test_sell_before_window_marks_truncated_cohort(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository, signature="entry-1", mint="mint-1")
    add_checkpoint(repository, entry, 10, 1.1)
    add_sell(repository, mint="mint-1", elapsed_seconds=10)

    report = load_performance(database, "wallet", intervals=(10, 20, 30))
    performance = report.entries[0]

    assert performance.window_seconds == 30
    assert performance.exit_elapsed_seconds == 10
    assert performance.exited_before_window is True
    assert len(report.truncated_entries) == 1
    assert report.complete_stats.entries == 0
    assert report.truncated_stats.entries == 1
    assert report.truncated_stats.mean_final_return_pct == Decimal("10.0")
    assert report.exited_count == 1


def test_sell_after_window_end_is_not_truncated(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = make_entry(repository, signature="entry-1", mint="mint-1")
    for elapsed, price in ((10, 1.1), (20, 1.2), (30, 1.15)):
        add_checkpoint(repository, entry, elapsed, price)
    add_sell(repository, mint="mint-1", elapsed_seconds=45)

    report = load_performance(database, "wallet", intervals=(10, 20, 30))
    performance = report.entries[0]

    assert performance.exit_elapsed_seconds == 45
    assert performance.exited_before_window is False
    assert performance.window_complete is True
    assert len(report.complete_entries) == 1
    assert report.truncated_entries == ()
    assert report.exited_count == 0


def test_cohorts_split_complete_and_truncated_returns(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    complete = make_entry(repository, signature="complete", mint="mint-a")
    truncated = make_entry(repository, signature="truncated", mint="mint-b")
    for elapsed in (10, 20, 30):
        add_checkpoint(repository, complete, elapsed, 1.1)
    add_checkpoint(repository, truncated, 10, 0.95)
    add_sell(
        repository,
        mint="mint-b",
        elapsed_seconds=10,
        signature="sell-truncated",
    )

    report = load_performance(database, "wallet", intervals=(10, 20, 30))

    assert report.complete_stats.entries == 1
    assert report.complete_stats.mean_final_return_pct == Decimal("10.0")
    assert report.truncated_stats.entries == 1
    assert report.truncated_stats.mean_final_return_pct == Decimal("-5.0")
    assert report.exited_count == 1


def test_report_dict_is_json_serializable(tmp_path: Path):
    report = build_report(tmp_path, [(10, 1.1), (20, 1.2), (30, 1.15)])

    payload = json.dumps(report.to_dict())

    assert '"final_return_pct"' in payload
    assert '"per_entry"' in payload


def test_stored_per_entry_intervals_drive_expected_windows_and_coverage(
    tmp_path: Path,
):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry_a = make_entry(repository, signature="entry-a", mint="mint-a")
    add_checkpoint(repository, entry_a, 5, 1.1)
    add_checkpoint(repository, entry_a, 15, 1.2)
    trade_a = repository.get_trade("entry-a", "wallet")
    assert trade_a is not None
    repository.start_observation(trade_a, 15, intervals=(5, 15))

    entry_b = make_entry(repository, signature="entry-b", mint="mint-b")
    add_checkpoint(repository, entry_b, 10, 0.9)
    trade_b = repository.get_trade("entry-b", "wallet")
    assert trade_b is not None
    repository.start_observation(trade_b, 30, intervals=(10, 20, 30))

    report = load_performance(database, "wallet")
    by_signature = {
        performance.signature: performance for performance in report.entries
    }
    perf_a = by_signature["entry-a"]
    perf_b = by_signature["entry-b"]

    assert perf_a.expected_intervals == (5, 15)
    assert perf_a.expected_checkpoints == 2
    assert perf_a.window_seconds == 15
    assert perf_a.window_complete is True
    assert perf_a.coverage_pct == Decimal("100")

    assert perf_b.expected_intervals == (10, 20, 30)
    assert perf_b.expected_checkpoints == 3
    assert perf_b.window_seconds == 30
    assert perf_b.window_complete is False
    assert float(perf_b.coverage_pct) == pytest.approx(33.3333, abs=1e-3)

    payload = report.to_dict()
    rows = {row["signature"]: row for row in payload["per_entry"]}
    assert rows["entry-a"]["expected_intervals"] == [5, 15]
    assert rows["entry-b"]["expected_intervals"] == [10, 20, 30]

    explicit = load_performance(database, "wallet", intervals=(10,))
    assert explicit.entries[0].expected_intervals == (10,)
