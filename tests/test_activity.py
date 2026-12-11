import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.trade import Trade
from app.observation.tracker import observe_entry

ENTRY_TIME = datetime(2024, 3, 9, 16, 0, tzinfo=timezone.utc)
ENTRY_TIMESTAMP = int(ENTRY_TIME.timestamp())


def make_trade(
    *,
    signature: str,
    side: str,
    timestamp: int,
    token_amount: str,
    gross: str,
    fee: str,
    net: str,
) -> Trade:
    return Trade(
        signature=signature,
        timestamp=timestamp,
        wallet="wallet",
        side=side,
        mint="mint",
        sol_amount=Decimal(net),
        token_amount=Decimal(token_amount),
        gross_sol=Decimal(gross),
        fee_sol=Decimal(fee),
        net_sol=Decimal(net),
        tx_fee_sol=Decimal("0.000045"),
    )


def seed_trades(repository: TradeRepository) -> EntrySnapshot:
    buy = make_trade(
        signature="entry",
        side="buy",
        timestamp=ENTRY_TIMESTAMP,
        token_amount="100",
        gross="0.01",
        fee="0.0001",
        net="0.0099",
    )
    repository.save_trade(buy)
    entry = EntrySnapshot.from_trade(
        buy, observed_at=ENTRY_TIME + timedelta(seconds=1)
    )
    repository.save_entry_snapshot(entry)

    repository.save_trade(
        make_trade(
            signature="buy-15",
            side="buy",
            timestamp=ENTRY_TIMESTAMP + 5,
            token_amount="100",
            gross="0.02",
            fee="0.0002",
            net="0.0198",
        )
    )
    repository.save_trade(
        make_trade(
            signature="sell-25",
            side="sell",
            timestamp=ENTRY_TIMESTAMP + 15,
            token_amount="-100",
            gross="0.03",
            fee="0.0003",
            net="0.0297",
        )
    )
    return entry


def test_activity_window_uses_gross_and_half_open_windows(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    seed_trades(repository)

    first = repository.get_activity_in_window(
        "mint",
        "wallet",
        ENTRY_TIMESTAMP,
        ENTRY_TIMESTAMP + 10,
        include_start=True,
        basis="gross",
    )
    assert first == {
        "buy_volume": Decimal("0.03"),
        "sell_volume": None,
        "total_volume": Decimal("0.03"),
        "net_flow": Decimal("0.03"),
        "buy_count": 2,
        "sell_count": None,
    }

    entry_excluded = repository.get_activity_in_window(
        "mint",
        "wallet",
        ENTRY_TIMESTAMP,
        ENTRY_TIMESTAMP + 10,
        include_start=False,
        basis="gross",
    )
    assert entry_excluded["buy_volume"] == Decimal("0.02")
    assert entry_excluded["buy_count"] == 1
    assert entry_excluded["sell_volume"] is None

    interval = repository.get_activity_in_window(
        "mint",
        "wallet",
        ENTRY_TIMESTAMP + 10,
        ENTRY_TIMESTAMP + 20,
        include_start=False,
        basis="gross",
    )
    assert interval["sell_volume"] == Decimal("0.03")
    assert interval["buy_volume"] is None

    cumulative = repository.get_activity_in_window(
        "mint",
        "wallet",
        ENTRY_TIMESTAMP,
        ENTRY_TIMESTAMP + 30,
        include_start=True,
        basis="gross",
    )
    assert cumulative["buy_volume"] == Decimal("0.03")
    assert cumulative["sell_volume"] == Decimal("0.03")
    assert cumulative["total_volume"] == Decimal("0.06")
    assert cumulative["net_flow"] is None

    net = repository.get_activity_in_window(
        "mint",
        "wallet",
        ENTRY_TIMESTAMP,
        ENTRY_TIMESTAMP + 30,
        include_start=True,
        basis="net",
    )
    assert net["buy_volume"] == Decimal("0.0297")
    assert net["sell_volume"] == Decimal("0.0297")
    assert net["total_volume"] == Decimal("0.0594")


def test_observation_persists_cumulative_and_interval_activity(
    tmp_path: Path,
):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    entry = seed_trades(repository)
    current = [ENTRY_TIME]

    async def fake_sleep(seconds):
        current[0] += timedelta(seconds=seconds)

    async def collect_state(_entry):
        return {
            "price": "1",
            "source": "test",
            "market_data_time": current[0] - timedelta(seconds=1),
        }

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

    with get_connection(database) as connection:
        rows = connection.execute(
            "SELECT elapsed_seconds, buy_volume, sell_volume, "
            "interval_buy_volume, interval_sell_volume, interval_net_flow, "
            "volume_basis, volume_source, volume_start_at, volume_end_at, "
            "market_data_time, market_data_age_ms "
            "FROM observation_snapshots ORDER BY elapsed_seconds"
        ).fetchall()

    first, second = rows
    assert first["elapsed_seconds"] == 10
    assert first["buy_volume"] == "0.03"
    assert first["sell_volume"] is None
    assert first["interval_buy_volume"] == "0.03"
    assert first["interval_sell_volume"] is None

    assert second["elapsed_seconds"] == 20
    assert second["buy_volume"] == "0.03"
    assert second["sell_volume"] == "0.03"
    assert second["interval_buy_volume"] is None
    assert second["interval_sell_volume"] == "0.03"
    assert second["interval_net_flow"] == "-0.03"

    assert first["volume_basis"] == "gross_sol"
    assert first["volume_source"] == "observed_trades"
    assert first["volume_start_at"] == ENTRY_TIME.isoformat()
    assert first["volume_end_at"] == (
        ENTRY_TIME + timedelta(seconds=10)
    ).isoformat()
    assert first["market_data_time"] == (
        ENTRY_TIME + timedelta(seconds=9)
    ).isoformat()
    assert first["market_data_age_ms"] == 1000.0
    assert second["market_data_age_ms"] == 1000.0
