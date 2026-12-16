from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.analytics.intelligence import build_intelligence
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade


def make_trade(
    *,
    signature: str,
    side: str,
    mint: str,
    timestamp: int,
    token_amount: float,
    gross_sol: float,
    fee_sol: float,
    net_sol: float,
    tx_fee_sol: float = 0.000005,
    latency: dict | None = None,
    program: str = "pump.fun",
) -> Trade:
    return Trade(
        signature=signature,
        timestamp=timestamp,
        wallet="wallet",
        side=side,
        mint=mint,
        sol_amount=Decimal(str(net_sol)),
        token_amount=Decimal(str(token_amount)),
        program=program,
        gross_sol=Decimal(str(gross_sol)),
        fee_sol=Decimal(str(fee_sol)),
        net_sol=Decimal(str(net_sol)),
        tx_fee_sol=Decimal(str(tx_fee_sol)),
        latency_ms=latency or {},
    )


def observation(
    entry: EntrySnapshot, *, elapsed: int, price: float, complete: bool
) -> ObservationSnapshot:
    base = int(entry.transaction_time.timestamp())
    return ObservationSnapshot(
        entry_snapshot_id=entry.entry_key,
        wallet_address=entry.wallet_address,
        token_mint=entry.token_mint,
        observed_at=datetime.fromtimestamp(base + elapsed, tz=timezone.utc),
        target_at=datetime.fromtimestamp(base + elapsed, tz=timezone.utc),
        elapsed_seconds=elapsed,
        price_sol=Decimal(str(price)),
        bonding_curve_complete=complete,
        source="onchain",
    )


def seed_database(path: str) -> TradeRepository:
    repository = TradeRepository(path)

    buy_a = make_trade(
        signature="sig-a",
        side="buy",
        mint="mint-a",
        timestamp=1000,
        token_amount=100,
        gross_sol=1.0,
        fee_sol=0.01,
        net_sol=0.99,
        latency={
            "ingest_mode": "wss",
            "block_to_wss_ms": 100,
            "wss_to_rpc_ms": 50,
        },
    )
    sell_a = make_trade(
        signature="sell-a",
        side="sell",
        mint="mint-a",
        timestamp=1100,
        token_amount=-100,
        gross_sol=2.0,
        fee_sol=0.02,
        net_sol=1.98,
        latency={
            "ingest_mode": "wss",
            "block_to_wss_ms": 200,
            "wss_to_rpc_ms": 60,
        },
        program="pump_amm",
    )
    buy_b = make_trade(
        signature="sig-b",
        side="buy",
        mint="mint-b",
        timestamp=2000,
        token_amount=100,
        gross_sol=1.0,
        fee_sol=0.01,
        net_sol=0.99,
        latency={
            "ingest_mode": "backfill",
            "block_to_wss_ms": 999999,
            "wss_to_rpc_ms": 999999,
        },
    )
    sell_b = make_trade(
        signature="sell-b",
        side="sell",
        mint="mint-b",
        timestamp=2100,
        token_amount=-100,
        gross_sol=0.5,
        fee_sol=0.005,
        net_sol=0.495,
        latency={
            "ingest_mode": "wss",
            "block_to_wss_ms": 300,
            "wss_to_rpc_ms": 70,
        },
    )
    for trade in (buy_a, sell_a, buy_b, sell_b):
        repository.save_trade(trade)

    entry_a = EntrySnapshot.from_trade(
        buy_a,
        observed_at=datetime.fromtimestamp(1001, tz=timezone.utc),
        onchain_state={
            "market_cap_sol": Decimal("100"),
            "liquidity_sol": Decimal("20"),
        },
    )
    entry_b = EntrySnapshot.from_trade(
        buy_b,
        observed_at=datetime.fromtimestamp(2100, tz=timezone.utc),
        onchain_state={
            "market_cap_sol": Decimal("50"),
            "liquidity_sol": Decimal("10"),
        },
    )
    entry_c = EntrySnapshot(
        wallet_address="wallet",
        token_mint="mint-c",
        transaction_signature="sig-c",
        slot=None,
        transaction_time=datetime.fromtimestamp(3000, tz=timezone.utc),
        observed_at=datetime.fromtimestamp(4000, tz=timezone.utc),
        snapshot_created_at=datetime.fromtimestamp(4000, tz=timezone.utc),
        detection_latency_ms=1_000_000.0,
        sol_spent=Decimal("1"),
        token_amount=Decimal("100"),
        gross_sol_spent=Decimal("1"),
        tx_fee_sol=Decimal("0.000005"),
        market_cap_sol_at_entry=Decimal("25"),
        liquidity_sol_at_entry=Decimal("3"),
    )
    for entry in (entry_a, entry_b, entry_c):
        repository.save_entry_snapshot(entry)

    repository.save_observation_snapshot(
        observation(entry_a, elapsed=10, price=0.012, complete=False)
    )
    repository.save_observation_snapshot(
        observation(entry_b, elapsed=10, price=0.005, complete=True)
    )

    repository.start_observation(buy_a, 60)
    repository.finish_observation("sig-a:wallet")
    repository.start_observation(buy_b, 60)
    repository.finish_observation("sig-b:wallet")
    repository.skip_observation("sig-c:wallet", reason="stale_entry")
    return repository


def test_intelligence_consistency_latency_ranges_and_graduation(tmp_path):
    repository = seed_database(str(tmp_path / "collector.db"))

    row = build_intelligence(
        repository.database_path, "wallet", label="wallet_1"
    )

    assert row.label == "wallet_1"
    assert row.trades == 4
    assert row.buys == 2
    assert row.sells == 2
    assert row.backfilled_trades == 1
    assert row.active_span_hours is not None
    assert row.active_span_hours > 0

    assert row.round_trips == 2
    assert row.multi_venue_round_trips == 1
    assert row.curve_to_pool_round_trips == 1
    assert float(row.win_rate_pct) == pytest.approx(50.0)
    assert float(row.profit_factor) == pytest.approx(1.9405, rel=1e-3)
    assert float(row.mean_return_pct) == pytest.approx(23.7489, rel=1e-3)
    assert float(row.return_std_pct) == pytest.approx(74.2496, rel=1e-3)
    assert float(row.return_cv_pct) == pytest.approx(312.6, rel=1e-2)
    assert float(row.mean_multiple) == pytest.approx(1.23749, rel=1e-3)
    assert row.max_consecutive_losses == 1

    assert float(row.mean_holding_seconds) == pytest.approx(100.0)
    assert float(row.median_holding_seconds) == pytest.approx(100.0)
    assert float(row.mean_time_to_peak_seconds) == pytest.approx(10.0)

    assert row.entries == 3
    assert row.priced_entries == 2
    assert row.skipped_observations == 1

    latency = {item.metric: item for item in row.latency}
    # The backfilled buy is excluded from live block/WSS latency.
    assert latency["block_to_wss_ms"].count == 3
    assert float(latency["block_to_wss_ms"].mean_ms) == pytest.approx(200.0)
    assert float(latency["block_to_wss_ms"].max_ms) == pytest.approx(300.0)
    # The backfilled entry is excluded from transaction -> snapshot latency.
    assert latency["detection_latency_ms"].count == 1
    assert float(latency["detection_latency_ms"].mean_ms) == pytest.approx(
        1000.0
    )

    market_cap = {bucket.label: bucket for bucket in row.market_cap_ranges}
    assert market_cap["50-100 SOL"].entries == 1
    assert float(market_cap["50-100 SOL"].mean_final_return_pct) == pytest.approx(
        -50.0
    )
    assert market_cap["100-250 SOL"].entries == 1
    assert float(
        market_cap["100-250 SOL"].mean_final_return_pct
    ) == pytest.approx(20.0)
    assert market_cap["25-50 SOL"].entries == 1
    assert market_cap["25-50 SOL"].priced == 0

    liquidity = {bucket.label: bucket for bucket in row.liquidity_ranges}
    assert liquidity["10-25 SOL"].entries == 2
    assert liquidity["10-25 SOL"].priced == 2
    assert float(liquidity["10-25 SOL"].mean_final_return_pct) == pytest.approx(
        -15.0
    )
    assert liquidity["2-5 SOL"].entries == 1
    assert liquidity["2-5 SOL"].priced == 0

    assert row.graduation.graduated.entries == 1
    assert row.graduation.graduated.priced == 1
    assert float(
        row.graduation.graduated.mean_final_return_pct
    ) == pytest.approx(-50.0)
    assert row.graduation.not_graduated.entries == 1
    assert float(
        row.graduation.not_graduated.mean_final_return_pct
    ) == pytest.approx(20.0)
    assert row.graduation.unknown_entries == 1


def test_skipped_observation_is_recorded_and_not_a_window(tmp_path):
    repository = seed_database(str(tmp_path / "collector.db"))

    counts = repository.get_observation_status_counts("wallet")
    assert counts["complete"] == 2
    assert counts["skipped:stale_entry"] == 1

    durations = repository.get_observation_durations("wallet")
    assert "sig-a:wallet" in durations
    assert "sig-b:wallet" in durations
    assert "sig-c:wallet" not in durations


def test_intelligence_serializes_nested_sections(tmp_path):
    repository = seed_database(str(tmp_path / "collector.db"))
    row = build_intelligence(repository.database_path, "wallet")
    payload = row.to_dict()

    assert payload["wallet"] == "wallet_1"
    assert payload["multi_venue_round_trips"] == 1
    assert payload["curve_to_pool_round_trips"] == 1
    assert payload["return_pct"]["max_consecutive_losses"] == 1
    assert payload["multiple"]["mean"] is not None
    assert payload["graduation"]["unknown_entries"] == 1
    assert len(payload["market_cap_ranges"]) == 6
    assert len(payload["liquidity_ranges"]) == 5
    assert payload["latency"]
