import sqlite3
from datetime import datetime, timezone
from decimal import Decimal

from app.analytics.intelligence import build_intelligence
from app.analytics.positions import reconstruct_positions
from app.analytics.wallet_stats import load_performance
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.observation import ObservationSnapshot
from app.models.trade import Trade
from app.strategy.backtest import run_backtest

ENTRY_TS = 1_710_000_000


def buy(signature: str, wallet: str, mint: str = "mint") -> Trade:
    return Trade(
        signature=signature,
        timestamp=ENTRY_TS,
        wallet=wallet,
        side="buy",
        mint=mint,
        sol_amount=Decimal("0.99"),
        token_amount=Decimal("99"),
        gross_sol=Decimal("1.0"),
        fee_sol=Decimal("0.01"),
        net_sol=Decimal("0.99"),
        tx_fee_sol=Decimal("0.000005"),
    )


def sell(signature: str, wallet: str, *, gross: str, mint: str = "mint") -> Trade:
    gross_value = Decimal(gross)
    fee = gross_value * Decimal("0.01")
    return Trade(
        signature=signature,
        timestamp=ENTRY_TS + 100,
        wallet=wallet,
        side="sell",
        mint=mint,
        sol_amount=gross_value - fee,
        token_amount=Decimal("-99"),
        gross_sol=gross_value,
        fee_sol=fee,
        net_sol=gross_value - fee,
        tx_fee_sol=Decimal("0.000005"),
    )


def entry(trade: Trade) -> EntrySnapshot:
    return EntrySnapshot.from_trade(
        trade,
        observed_at=datetime.fromtimestamp(ENTRY_TS + 1, tz=timezone.utc),
        onchain_state={
            "market_cap_sol": Decimal("100"),
            "liquidity_sol": Decimal("20"),
        },
    )


def observation(
    snapshot: EntrySnapshot, *, price: float, elapsed: int = 10
) -> ObservationSnapshot:
    return ObservationSnapshot(
        entry_snapshot_id=snapshot.entry_key,
        wallet_address=snapshot.wallet_address,
        token_mint=snapshot.token_mint,
        observed_at=datetime.fromtimestamp(
            ENTRY_TS + elapsed, tz=timezone.utc
        ),
        elapsed_seconds=elapsed,
        price_sol=Decimal(str(price)),
        bonding_curve_complete=False,
        source="onchain",
    )


def test_same_signature_is_attributed_to_each_watched_wallet(tmp_path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)

    trade_a = buy("shared", "wallet-a")
    trade_b = buy("shared", "wallet-b")
    repository.save_trade(trade_a)
    repository.save_trade(trade_b)
    repository.save_trade(sell("sell-a", "wallet-a", gross="1.2"))
    repository.save_trade(sell("sell-b", "wallet-b", gross="0.8"))

    entry_a = entry(trade_a)
    entry_b = entry(trade_b)
    repository.save_entry_snapshot(entry_a)
    repository.save_entry_snapshot(entry_b)

    repository.save_observation_snapshot(observation(entry_a, price=0.012))
    repository.save_observation_snapshot(observation(entry_b, price=0.008))

    assert repository.has_trade("shared", "wallet-a") is True
    assert repository.has_trade("shared", "wallet-b") is True
    assert repository.has_trade("shared", "wallet-c") is False
    assert len(repository.get_trades()) == 4
    assert len(repository.get_trades("wallet-a")) == 2
    assert len(repository.get_trades("wallet-b")) == 2
    assert len(repository.get_entry_snapshots()) == 2
    assert len(repository.get_observation_snapshots()) == 2

    entries = {item.wallet_address: item for item in repository.get_entry_snapshots()}
    assert entries["wallet-a"].entry_key == "shared:wallet-a"
    assert entries["wallet-b"].entry_key == "shared:wallet-b"

    performance_a = load_performance(database, "wallet-a")
    performance_b = load_performance(database, "wallet-b")
    assert len(performance_a.round_trips) == 1
    assert len(performance_b.round_trips) == 1

    positions_a = reconstruct_positions(database, "wallet-a")
    positions_b = reconstruct_positions(database, "wallet-b")
    assert len(positions_a.positions) == 1
    assert len(positions_b.positions) == 1
    assert positions_a.positions[0].wallet == "wallet-a"
    assert positions_b.positions[0].wallet == "wallet-b"
    assert positions_a.positions[0].max_multiple is not None
    assert positions_b.positions[0].max_multiple is not None

    intelligence_a = build_intelligence(database, "wallet-a")
    intelligence_b = build_intelligence(database, "wallet-b")
    assert intelligence_a.entries == 1
    assert intelligence_b.entries == 1
    assert intelligence_a.priced_entries == 1
    assert intelligence_b.priced_entries == 1

    backtest_a = run_backtest(database, wallet="wallet-a")
    backtest_b = run_backtest(database, wallet="wallet-b")
    assert len(backtest_a.trades) == 1
    assert len(backtest_b.trades) == 1
    assert backtest_a.trades[0].wallet == "wallet-a"
    assert backtest_b.trades[0].wallet == "wallet-b"


def test_seen_signatures_are_per_wallet_and_seeded_from_trades(tmp_path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)

    repository.mark_signature_seen("shared", ("wallet-a", "wallet-b"))
    assert repository.has_seen_signature("shared", "wallet-a") is True
    assert repository.has_seen_signature("shared", "wallet-b") is True
    assert repository.has_seen_signature("shared", "wallet-c") is False

    repository.save_trade(buy("existing", "wallet-a"))
    reopened = TradeRepository(database)
    assert reopened.has_seen_signature("existing", "wallet-a") is True


def test_legacy_single_key_schema_is_migrated_to_entry_keys(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE trades (
            signature TEXT PRIMARY KEY,
            timestamp INTEGER,
            timestamp_human TEXT,
            wallet TEXT NOT NULL,
            side TEXT NOT NULL,
            mint TEXT NOT NULL,
            sol_amount TEXT NOT NULL,
            token_amount TEXT NOT NULL,
            program TEXT NOT NULL,
            latency_json TEXT NOT NULL
        );
        CREATE TABLE entry_snapshots (
            transaction_signature TEXT PRIMARY KEY,
            wallet_address TEXT NOT NULL,
            token_mint TEXT NOT NULL,
            slot INTEGER,
            transaction_time TEXT,
            observed_at TEXT NOT NULL,
            snapshot_created_at TEXT NOT NULL,
            detection_latency_ms REAL,
            sol_spent TEXT NOT NULL,
            token_amount TEXT NOT NULL,
            source TEXT NOT NULL,
            raw_reference_json TEXT
        );
        CREATE TABLE observation_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_snapshot_id TEXT NOT NULL,
            wallet_address TEXT NOT NULL,
            token_mint TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            elapsed_seconds INTEGER NOT NULL,
            source TEXT NOT NULL DEFAULT 'unknown',
            UNIQUE(entry_snapshot_id, elapsed_seconds)
        );
        CREATE TABLE observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            signature TEXT NOT NULL UNIQUE,
            started_at TEXT NOT NULL,
            ends_at TEXT NOT NULL,
            status TEXT NOT NULL
        );
        """
    )
    connection.execute(
        "INSERT INTO trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "sig",
            1710000000,
            None,
            "wallet-a",
            "buy",
            "mint",
            "1",
            "100",
            "pump.fun",
            "{}",
        ),
    )
    connection.execute(
        """
        INSERT INTO entry_snapshots (
            transaction_signature, wallet_address, token_mint, slot,
            transaction_time, observed_at, snapshot_created_at,
            detection_latency_ms, sol_spent, token_amount, source,
            raw_reference_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "sig",
            "wallet-a",
            "mint",
            1,
            "2024-03-09T16:00:00+00:00",
            "2024-03-09T16:00:01+00:00",
            "2024-03-09T16:00:01+00:00",
            1000.0,
            "1",
            "100",
            "on_chain",
            None,
        ),
    )
    connection.execute(
        """
        INSERT INTO observation_snapshots (
            entry_snapshot_id, wallet_address, token_mint, observed_at,
            elapsed_seconds, source
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "sig",
            "wallet-a",
            "mint",
            "2024-03-09T16:00:10+00:00",
            10,
            "onchain",
        ),
    )
    connection.execute(
        """
        INSERT INTO observations (signature, started_at, ends_at, status)
        VALUES (?, ?, ?, ?)
        """,
        (
            "sig",
            "2024-03-09T16:00:00+00:00",
            "2024-03-09T16:01:00+00:00",
            "complete",
        ),
    )
    connection.commit()
    connection.close()

    repository = TradeRepository(str(path))

    entries = repository.get_entry_snapshots()
    assert len(entries) == 1
    assert entries[0].entry_key == "sig:wallet-a"

    observations = repository.get_observation_snapshots()
    assert len(observations) == 1
    assert observations[0].entry_snapshot_id == "sig:wallet-a"

    assert repository.get_observation_status_counts("wallet-a") == {
        "complete": 1
    }
    assert "sig:wallet-a" in repository.get_observation_durations("wallet-a")

    trade_pk = [
        row[1]
        for row in sqlite3.connect(str(path)).execute(
            "PRAGMA table_info(trades)"
        )
        if row[5]
    ]
    assert trade_pk == ["signature", "wallet"]

    # The composite key now accepts a second wallet in the same transaction.
    repository.save_trade(buy("sig", "wallet-b"))
    assert len(repository.get_trades()) == 2
    assert len(repository.get_trades("wallet-b")) == 1
