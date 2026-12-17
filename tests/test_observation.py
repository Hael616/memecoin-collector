import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.trade import Trade
from app.observability import reset_metrics, set_wallet_labels, snapshot
from app.observation.tracker import observe_entry


def make_entry(
    repository: TradeRepository,
    *,
    signature: str = "observation-trade",
    mint: str = "mint",
    wallet: str = "wallet",
    timestamp: int = 1710000000,
    program: str = "pump.fun",
) -> EntrySnapshot:
    trade = Trade(
        signature=signature,
        timestamp=timestamp,
        wallet=wallet,
        side="buy",
        mint=mint,
        sol_amount=1.0,
        token_amount=100.0,
        program=program,
    )
    repository.save_trade(trade)
    entry = EntrySnapshot.from_trade(
        trade,
        observed_at=datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc),
    )
    repository.save_entry_snapshot(entry)
    return entry


def test_observation_persists_each_checkpoint(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    entry = make_entry(repository)
    waits = []
    current = [entry.transaction_time]

    async def fake_sleep(seconds):
        waits.append(seconds)
        current[0] += timedelta(seconds=seconds)

    async def collect_state(_entry):
        return {
            "price": "1.25",
            "market_cap_sol": "123.45",
            "liquidity": "20",
            "source": "test",
        }

    asyncio.run(
        observe_entry(
            entry,
            repository,
            collect_state,
            intervals=(10, 20, 30),
            sleep=fake_sleep,
            clock=lambda: current[0],
        )
    )

    with get_connection(str(tmp_path / "collector.db")) as connection:
        rows = connection.execute(
            "SELECT elapsed_seconds, price, market_cap_sol, liquidity, source "
            "FROM observation_snapshots ORDER BY elapsed_seconds"
        ).fetchall()
    assert waits == [10, 10, 10]
    assert [tuple(row) for row in rows] == [
        (10, "1.25", "123.45", "20", "test"),
        (20, "1.25", "123.45", "20", "test"),
        (30, "1.25", "123.45", "20", "test"),
    ]


def test_observation_failure_is_recorded_and_schedule_continues(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    entry = make_entry(repository)
    calls = 0

    async def collect_state(_entry):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("provider unavailable")
        return {"price": "2", "source": "test"}

    current = [entry.transaction_time]

    async def advancing_sleep(seconds):
        current[0] += timedelta(seconds=seconds)

    asyncio.run(
        observe_entry(
            entry,
            repository,
            collect_state,
            intervals=(10, 20),
            sleep=advancing_sleep,
            clock=lambda: current[0],
        )
    )

    with get_connection(str(tmp_path / "collector.db")) as connection:
        rows = connection.execute(
            "SELECT elapsed_seconds, source, raw_reference_json "
            "FROM observation_snapshots ORDER BY elapsed_seconds"
        ).fetchall()
    assert rows[0][1] == "error"
    assert "provider unavailable" in rows[0][2]
    assert rows[1][1] == "test"


def test_observation_without_transaction_time_does_not_start(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    trade = Trade(
        signature="no-time",
        timestamp=None,
        wallet="wallet",
        side="buy",
        mint="mint",
        sol_amount=1.0,
        token_amount=100.0,
    )
    repository.save_trade(trade)
    entry = EntrySnapshot.from_trade(
        trade,
        observed_at=datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc),
    )
    assert entry.transaction_time is None
    calls = 0

    async def fake_sleep(_seconds):
        raise AssertionError("should not sleep without an entry time")

    async def collect_state(_entry):
        nonlocal calls
        calls += 1
        return {}

    asyncio.run(
        observe_entry(
            entry,
            repository,
            collect_state,
            intervals=(10,),
            sleep=fake_sleep,
        )
    )

    with get_connection(str(tmp_path / "collector.db")) as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM observations"
        ).fetchone()[0]

    assert count == 0
    assert calls == 0


def test_late_checkpoint_is_skipped(tmp_path: Path, caplog):
    reset_metrics()
    set_wallet_labels(("wallet",))
    repository = TradeRepository(str(tmp_path / "collector.db"))
    entry = make_entry(repository)
    current = [entry.transaction_time]
    calls = {"count": 0}

    async def fake_sleep(seconds):
        calls["count"] += 1
        extra = 6 if calls["count"] == 1 else 0
        current[0] += timedelta(seconds=seconds + extra)

    async def collect_state(_entry):
        return {"price": "1.25", "source": "test"}

    with caplog.at_level("WARNING"):
        asyncio.run(
            observe_entry(
                entry,
                repository,
                collect_state,
                intervals=(10, 20),
                sleep=fake_sleep,
                clock=lambda: current[0],
            )
        )

    with get_connection(str(tmp_path / "collector.db")) as connection:
        rows = connection.execute(
            "SELECT elapsed_seconds FROM observation_snapshots "
            "ORDER BY elapsed_seconds"
        ).fetchall()

    assert [row[0] for row in rows] == [20]
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "checkpoint_skipped"
    )
    assert record.fields["wallet"] == "wallet_1"
    assert record.fields["mint"] == "mint"
    assert record.fields["signature"] == "observation-trade"
    assert record.fields["reason"] == "late_checkpoint"
    assert record.fields["elapsed_seconds"] == 10
    assert snapshot()["checkpoints_skipped{reason=late_checkpoint}"] == 1


def test_stale_backfilled_entry_does_not_create_observations(
    tmp_path: Path, caplog
):
    reset_metrics()
    set_wallet_labels(("wallet",))
    repository = TradeRepository(str(tmp_path / "collector.db"))
    entry = make_entry(repository)
    calls = 0

    async def fake_sleep(_seconds):
        raise AssertionError("a stale entry must not wait for checkpoints")

    async def collect_state(_entry):
        nonlocal calls
        calls += 1
        return {"price": "1", "source": "test"}

    # Two hours after the entry: every checkpoint window has already elapsed.
    observed_later = entry.transaction_time + timedelta(hours=2)

    with caplog.at_level("WARNING"):
        asyncio.run(
            observe_entry(
                entry,
                repository,
                collect_state,
                intervals=(10, 20, 30),
                sleep=fake_sleep,
                clock=lambda: observed_later,
            )
        )

    with get_connection(str(tmp_path / "collector.db")) as connection:
        observations = connection.execute(
            "SELECT status FROM observations"
        ).fetchall()
        snapshots = connection.execute(
            "SELECT COUNT(*) FROM observation_snapshots"
        ).fetchone()[0]

    assert [row["status"] for row in observations] == ["skipped:stale_entry"]
    assert snapshots == 0
    assert calls == 0
    assert repository.get_observation_intervals() == {
        "observation-trade:wallet": (10, 20, 30)
    }
    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "observation_skipped"
        and item.fields["reason"] == "stale_entry"
    )
    assert record.fields["wallet"] == "wallet_1"
    assert record.fields["mint"] == "mint"
    assert record.fields["signature"] == "observation-trade"
    assert snapshot()["observations_skipped{reason=stale_entry}"] == 1


def test_per_entry_horizon_rules_resolve_and_persist_schedules(tmp_path: Path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    mint_entry = make_entry(
        repository,
        signature="sig-mint",
        mint="special-mint",
        timestamp=1710000000,
    )
    program_entry = make_entry(
        repository,
        signature="sig-program",
        mint="other-mint",
        timestamp=1710000100,
        program="pump_amm",
    )
    rules = {
        "mint:special-mint": (5, 10),
        "program:pump_amm": (15,),
    }

    def run(entry: EntrySnapshot) -> list[float]:
        waits: list[float] = []
        current = [entry.transaction_time]

        async def fake_sleep(seconds):
            waits.append(seconds)
            current[0] += timedelta(seconds=seconds)

        async def collect_state(_entry):
            return {"price": "1", "source": "test"}

        asyncio.run(
            observe_entry(
                entry,
                repository,
                collect_state,
                horizon_rules=rules,
                default_intervals=(60,),
                sleep=fake_sleep,
                clock=lambda: current[0],
            )
        )
        return waits

    assert run(mint_entry) == [5, 5]
    assert run(program_entry) == [15]
    assert repository.get_observation_intervals() == {
        "sig-mint:wallet": (5, 10),
        "sig-program:wallet": (15,),
    }
    assert repository.get_observation_durations() == {
        "sig-mint:wallet": 10,
        "sig-program:wallet": 15,
    }
