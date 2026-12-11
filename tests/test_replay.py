import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.database.replay import replay_transactions
from app.database.repositories import TradeRepository
from app.models.trade import Trade

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


def test_raw_transaction_round_trip_and_idempotency(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    payload = load_fixture("amm_wsol_jupiter_buy.json")

    assert repository.save_raw_transaction(
        payload["signature"],
        payload["transaction"],
        parser_version="test-1",
    )
    assert not repository.save_raw_transaction(
        payload["signature"], payload["transaction"]
    )
    assert repository.count_raw_transactions() == 1

    raw = repository.get_raw_transaction(payload["signature"])
    assert raw is not None
    assert raw.signature == payload["signature"]
    assert raw.parser_version == "test-1"
    assert raw.transaction["slot"] == payload["transaction"]["slot"]

    assert repository.get_raw_transactions() == [raw]
    assert repository.get_raw_transactions(since=raw.block_time) == [raw]
    assert repository.get_raw_transactions(since=(raw.block_time or 0) + 1) == []
    assert len(repository.get_raw_transactions(limit=1)) == 1


def test_replay_writes_corrected_trade_into_target(tmp_path: Path):
    source_database = str(tmp_path / "source.db")
    target_database = str(tmp_path / "target.db")
    source = TradeRepository(source_database)
    payload = load_fixture("amm_wsol_jupiter_sell.json")
    source.save_raw_transaction(
        payload["signature"], payload["transaction"]
    )
    source.save_trade(
        Trade(
            signature=payload["signature"],
            timestamp=payload["transaction"].get("blockTime"),
            wallet=payload["wallet"],
            side="sell",
            mint="old-mint",
            sol_amount=Decimal("1"),
            token_amount=Decimal("1"),
            gross_sol=Decimal("1"),
            fee_sol=Decimal("0"),
            net_sol=Decimal("1"),
            tx_fee_sol=Decimal("0"),
        )
    )

    report = replay_transactions(
        source_database,
        target_database,
        wallets=(payload["wallet"],),
    )

    assert report.raw_count == 1
    assert report.classified == 1
    assert report.changed == 1
    assert report.changed_signatures == (payload["signature"],)
    target = TradeRepository(target_database)
    trades = target.get_trades()
    assert len(trades) == 1
    assert trades[0].gross_sol == Decimal("4.948906527")
    assert trades[0].net_sol == Decimal("4.925712035")


def test_replay_skips_non_trade(tmp_path: Path):
    source_database = str(tmp_path / "source.db")
    target_database = str(tmp_path / "target.db")
    source = TradeRepository(source_database)
    source.save_raw_transaction(
        "not-a-trade",
        {
            "slot": 1,
            "blockTime": 1710000000,
            "meta": {"logMessages": ["Program log: something else"]},
            "transaction": {"message": {"accountKeys": []}},
        },
    )

    report = replay_transactions(
        source_database, target_database, wallets=("wallet",)
    )

    assert report.raw_count == 1
    assert report.skipped == 1
    assert report.classified == 0
    assert TradeRepository(target_database).get_trades() == []


def test_dry_run_does_not_create_target(tmp_path: Path):
    source_database = str(tmp_path / "source.db")
    target_database = tmp_path / "target.db"
    source = TradeRepository(source_database)
    payload = load_fixture("amm_wsol_jupiter_buy.json")
    source.save_raw_transaction(
        payload["signature"], payload["transaction"]
    )

    report = replay_transactions(
        source_database,
        None,
        wallets=(payload["wallet"],),
        dry_run=True,
    )

    assert report.classified == 1
    assert not target_database.exists()


def test_replay_refuses_to_write_into_source(tmp_path: Path):
    database = str(tmp_path / "collector.db")

    with pytest.raises(ValueError, match="must differ"):
        replay_transactions(database, database, dry_run=False)

    with pytest.raises(ValueError, match="required"):
        replay_transactions(database, None, dry_run=False)
