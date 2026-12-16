import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from app.analytics.positions import (
    format_report,
    reconstruct_positions,
    report_to_dict,
)
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade

BASE_TIME = datetime(2024, 3, 9, 16, 0, tzinfo=timezone.utc)
BASE_TIMESTAMP = int(BASE_TIME.timestamp())


def add_buy(
    repository: TradeRepository,
    *,
    signature: str,
    mint: str = "mint",
    tokens: Decimal = Decimal("100"),
    gross: Decimal = Decimal("1"),
    fee: Decimal = Decimal("0.01"),
    tx_fee: Decimal = Decimal("0.000045"),
    timestamp: int = BASE_TIMESTAMP,
    program: str = "pump.fun",
) -> EntrySnapshot:
    trade = Trade(
        signature=signature,
        timestamp=timestamp,
        wallet="wallet",
        side="buy",
        mint=mint,
        sol_amount=gross - fee,
        token_amount=tokens,
        program=program,
        gross_sol=gross,
        fee_sol=fee,
        net_sol=gross - fee,
        tx_fee_sol=tx_fee,
    )
    repository.save_trade(trade)
    entry = EntrySnapshot.from_trade(
        trade,
        observed_at=datetime.fromtimestamp(timestamp, tz=timezone.utc)
        + timedelta(seconds=1),
    )
    repository.save_entry_snapshot(entry)
    return entry


def add_sell(
    repository: TradeRepository,
    *,
    signature: str,
    mint: str = "mint",
    tokens: Decimal = Decimal("40"),
    net: Decimal = Decimal("0.5"),
    fee: Decimal = Decimal("0.005"),
    tx_fee: Decimal = Decimal("0.000045"),
    timestamp: int = BASE_TIMESTAMP + 10,
    program: str = "pump.fun",
) -> None:
    repository.save_trade(
        Trade(
            signature=signature,
            timestamp=timestamp,
            wallet="wallet",
            side="sell",
            mint=mint,
            sol_amount=net + fee,
            token_amount=-tokens,
            program=program,
            gross_sol=net + fee,
            fee_sol=fee,
            net_sol=net,
            tx_fee_sol=tx_fee,
        )
    )


def add_observation(
    repository: TradeRepository,
    entry: EntrySnapshot,
    *,
    elapsed: int,
    price: Decimal,
) -> None:
    target = entry.transaction_time + timedelta(seconds=elapsed)
    repository.save_observation_snapshot(
        ObservationSnapshot(
            entry_snapshot_id=entry.entry_key,
            wallet_address=entry.wallet_address,
            token_mint=entry.token_mint,
            observed_at=target,
            target_at=target,
            elapsed_seconds=elapsed,
            price_sol=price,
            source="solana",
        )
    )


def test_closed_position_metrics(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = add_buy(repository, signature="buy")
    add_sell(
        repository,
        signature="sell-1",
        tokens=Decimal("40"),
        net=Decimal("0.5"),
        timestamp=BASE_TIMESTAMP + 10,
    )
    add_sell(
        repository,
        signature="sell-2",
        tokens=Decimal("60"),
        net=Decimal("0.4"),
        timestamp=BASE_TIMESTAMP + 20,
    )
    for elapsed, price in ((10, "0.012"), (20, "0.015"), (30, "0.011")):
        add_observation(
            repository, entry, elapsed=elapsed, price=Decimal(price)
        )

    report = reconstruct_positions(database, "wallet")
    position = report.positions[0]

    assert position.status == "closed"
    assert position.tokens_bought == Decimal("100")
    assert position.tokens_sold == Decimal("100")
    assert position.open_tokens == Decimal("0")
    assert position.cost_basis_sol == Decimal("1.000045")
    assert position.proceeds_sol == Decimal("0.89991")
    assert position.realized_pnl_sol == Decimal("-0.100135")
    assert float(position.realized_pnl_pct) == pytest.approx(
        -10.0130, abs=1e-4
    )
    assert position.exit_price_sol == Decimal("0.009")
    assert position.holding_seconds == 20
    assert position.max_multiple == Decimal("1.5")
    assert position.time_to_peak_seconds == 20
    assert position.max_drawdown_pct == Decimal("-40")
    assert position.observation_count == 3


def test_partial_sell_has_realized_and_unrealized_pnl(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = add_buy(repository, signature="buy")
    add_sell(
        repository,
        signature="sell",
        tokens=Decimal("40"),
        net=Decimal("0.5"),
        timestamp=BASE_TIMESTAMP + 10,
    )
    for elapsed, price in ((10, "0.012"), (20, "0.013"), (30, "0.015")):
        add_observation(
            repository, entry, elapsed=elapsed, price=Decimal(price)
        )

    position = reconstruct_positions(database, "wallet").positions[0]

    assert position.status == "partial"
    assert position.open_tokens == Decimal("60")
    assert position.cost_basis_sol == Decimal("0.400018")
    assert position.realized_pnl_sol == Decimal("0.099937")
    assert position.unrealized_pnl_sol == Decimal("0.299973")
    assert position.total_pnl_sol == Decimal("0.399910")
    assert position.holding_seconds == 30
    assert position.latest_price_sol == Decimal("0.015")


def test_fifo_sell_spans_two_positions(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    add_buy(repository, signature="buy-a", timestamp=BASE_TIMESTAMP)
    add_buy(repository, signature="buy-b", timestamp=BASE_TIMESTAMP + 10)
    add_sell(
        repository,
        signature="sell",
        tokens=Decimal("150"),
        net=Decimal("1"),
        timestamp=BASE_TIMESTAMP + 20,
    )

    report = reconstruct_positions(database, "wallet")

    assert len(report.positions) == 2
    first, second = report.positions
    assert first.entry_signature == "buy-a"
    assert first.status == "closed"
    assert first.tokens_sold == Decimal("100")
    assert second.entry_signature == "buy-b"
    assert second.status == "partial"
    assert second.tokens_sold == Decimal("50")
    assert second.open_tokens == Decimal("50")
    assert report.unmatched_sell_tokens == Decimal("0")


def test_sell_without_buy_is_unmatched(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    add_sell(repository, signature="sell", tokens=Decimal("10"))

    report = reconstruct_positions(database, "wallet")

    assert report.positions == ()
    assert report.unmatched_sell_tokens == Decimal("10")


def test_position_report_formats_and_serializes(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = add_buy(repository, signature="buy")
    add_sell(
        repository,
        signature="sell",
        tokens=Decimal("100"),
        net=Decimal("1.2"),
        timestamp=BASE_TIMESTAMP + 10,
    )
    add_observation(
        repository, entry, elapsed=10, price=Decimal("0.015")
    )

    report = reconstruct_positions(database, "wallet")
    text = format_report(report, wallets=("wallet",))
    payload = report_to_dict(report, wallets=("wallet",))

    assert "wallet_1" in text
    assert "closed" in text
    assert "1.50x" in text
    assert payload["wallets"][0]["closed"] == 1
    assert payload["rows"][0]["wallet"] == "wallet_1"
    assert json.dumps(payload)


def test_curve_to_pool_round_trip_is_detected_and_reported(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = add_buy(
        repository,
        signature="curve-buy",
        tokens=Decimal("100"),
        gross=Decimal("1"),
        program="pump.fun",
    )
    add_sell(
        repository,
        signature="pool-sell",
        tokens=Decimal("100"),
        net=Decimal("1.2"),
        timestamp=BASE_TIMESTAMP + 30,
        program="pump_amm",
    )
    add_observation(repository, entry, elapsed=30, price=Decimal("0.015"))

    report = reconstruct_positions(database, "wallet")
    position = report.positions[0]

    assert position.entry_program == "pump.fun"
    assert position.exit_program == "pump_amm"
    assert position.exit_programs == ("pump_amm",)
    assert position.is_multi_venue is True
    assert position.is_curve_to_pool is True
    assert position.cost_basis_sol == Decimal("1.000045")
    assert position.proceeds_sol == Decimal("1.199955")
    assert position.realized_pnl_sol == Decimal("0.199910")
    assert report.multi_venue_positions == (position,)
    assert report.curve_to_pool_positions == (position,)

    text = format_report(report, wallets=("wallet",))
    payload = report_to_dict(report, wallets=("wallet",))
    row = payload["rows"][0]

    assert "Multi-venue round trips: 1 (curve -> pool: 1)" in text
    assert "pump.fun -> pump_amm" in text
    assert payload["multi_venue_positions"] == 1
    assert payload["curve_to_pool_positions"] == 1
    assert row["entry_program"] == "pump.fun"
    assert row["exit_program"] == "pump_amm"
    assert row["exit_programs"] == ["pump_amm"]
    assert row["is_multi_venue"] is True
    assert row["is_curve_to_pool"] is True


def test_single_venue_and_open_positions_are_not_multi_venue(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    add_buy(repository, signature="buy-same", mint="mint-a")
    add_sell(
        repository,
        signature="sell-same",
        mint="mint-a",
        tokens=Decimal("100"),
        timestamp=BASE_TIMESTAMP + 10,
    )
    add_buy(
        repository,
        signature="buy-open",
        mint="mint-b",
        timestamp=BASE_TIMESTAMP + 20,
    )
    add_buy(
        repository,
        signature="buy-pool",
        mint="mint-c",
        timestamp=BASE_TIMESTAMP + 30,
        program="pump_amm",
    )
    add_sell(
        repository,
        signature="sell-other-pool",
        mint="mint-c",
        tokens=Decimal("100"),
        timestamp=BASE_TIMESTAMP + 40,
        program="raydium_clmm",
    )

    report = reconstruct_positions(database, "wallet")
    by_mint = {position.mint: position for position in report.positions}

    assert by_mint["mint-a"].is_multi_venue is False
    assert by_mint["mint-a"].is_curve_to_pool is False
    assert by_mint["mint-b"].exit_program is None
    assert by_mint["mint-b"].is_multi_venue is False
    assert by_mint["mint-c"].is_multi_venue is True
    assert by_mint["mint-c"].is_curve_to_pool is False
    assert len(report.multi_venue_positions) == 1
    assert len(report.curve_to_pool_positions) == 0


def test_partial_exits_preserve_all_venue_programs(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    add_buy(repository, signature="buy", tokens=Decimal("100"))
    add_sell(
        repository,
        signature="sell-pool",
        tokens=Decimal("40"),
        net=Decimal("0.5"),
        timestamp=BASE_TIMESTAMP + 10,
        program="pump_amm",
    )
    add_sell(
        repository,
        signature="sell-other",
        tokens=Decimal("60"),
        net=Decimal("0.8"),
        timestamp=BASE_TIMESTAMP + 20,
        program="raydium_clmm",
    )

    position = reconstruct_positions(database, "wallet").positions[0]

    assert position.status == "closed"
    assert position.exit_programs == ("pump_amm", "raydium_clmm")
    assert position.exit_program == "pump_amm+raydium_clmm"
    assert position.is_multi_venue is True
    assert position.is_curve_to_pool is True
