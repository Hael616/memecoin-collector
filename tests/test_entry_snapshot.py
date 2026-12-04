from datetime import datetime, timezone
from decimal import Decimal

from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.models.entry_snapshot import EntrySnapshot
from app.models.trade import Trade


def make_buy() -> Trade:
    return Trade(
        signature="sig123",
        timestamp=1710000000,
        wallet="wallet123",
        side="buy",
        mint="mint123",
        sol_amount=1.2,
        token_amount=1000.5,
    )


def test_entry_snapshot_preserves_entry_facts_and_separates_times():
    observed_at = datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc)
    snapshot = EntrySnapshot.from_trade(make_buy(), observed_at=observed_at)

    assert snapshot.transaction_signature == "sig123"
    assert snapshot.wallet_address == "wallet123"
    assert snapshot.token_mint == "mint123"
    assert snapshot.sol_spent == Decimal("1.2")
    assert snapshot.token_amount == Decimal("1000.5")
    assert snapshot.transaction_time == datetime.fromtimestamp(
        1710000000, tz=timezone.utc
    )
    assert snapshot.observed_at == observed_at
    assert snapshot.detection_latency_ms == 1000.0
    assert snapshot.market_cap_at_entry is None


def test_entry_snapshot_rejects_sell_trade():
    sell = make_buy().__class__(**{**make_buy().__dict__, "side": "sell"})

    try:
        EntrySnapshot.from_trade(
            sell,
            observed_at=datetime.now(timezone.utc),
        )
    except ValueError as error:
        assert str(error) == "Entry snapshots can only be created from buy trades"
    else:
        raise AssertionError("sell trades must not create entry snapshots")


def test_repository_is_idempotent_and_does_not_overwrite_snapshot(tmp_path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    first = EntrySnapshot.from_trade(
        make_buy(), observed_at=datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc)
    )
    second = EntrySnapshot.from_trade(
        make_buy(), observed_at=datetime(2024, 3, 9, 16, 0, 2, tzinfo=timezone.utc)
    )

    assert repository.save_entry_snapshot(first) is True
    assert repository.save_entry_snapshot(second) is False

    with get_connection(str(tmp_path / "collector.db")) as connection:
        row = connection.execute(
            "SELECT observed_at, sol_spent FROM entry_snapshots WHERE transaction_signature = ?",
            ("sig123",),
        ).fetchone()

    assert row["observed_at"] == first.observed_at.isoformat()
    assert row["sol_spent"] == "1.2"


def make_sol_metric_buy() -> Trade:
    return Trade(
        signature="sol-metrics",
        timestamp=1710000000,
        wallet="wallet123",
        side="buy",
        mint="mint123",
        sol_amount=0.098765431,
        token_amount=2115987.286993,
        token_decimals=6,
        gross_sol=0.1,
        fee_sol=0.001234569,
        net_sol=0.098765431,
        tx_fee_sol=0.000045,
    )


def test_entry_snapshot_derives_entry_price_and_onchain_sol_metrics():
    snapshot = EntrySnapshot.from_trade(
        make_sol_metric_buy(),
        observed_at=datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc),
        onchain_state={
            "token_decimals": 6,
            "market_cap_sol": Decimal("46.7948957976"),
            "liquidity_sol": Decimal("77.622875424"),
        },
    )

    assert snapshot.token_decimals == 6
    assert snapshot.token_price_sol_at_entry == Decimal("0.098765431") / Decimal(
        "2115987.286993"
    )
    assert snapshot.gross_sol_spent == Decimal("0.1")
    assert snapshot.fee_sol == Decimal("0.001234569")
    assert snapshot.tx_fee_sol == Decimal("0.000045")
    assert snapshot.token_price_sol_at_entry_gross == Decimal("0.1") / Decimal(
        "2115987.286993"
    )
    assert snapshot.market_cap_sol_at_entry == Decimal("46.7948957976")
    assert snapshot.liquidity_sol_at_entry == Decimal("77.622875424")


def test_repository_persists_entry_sol_metrics(tmp_path):
    repository = TradeRepository(str(tmp_path / "collector.db"))
    snapshot = EntrySnapshot.from_trade(
        make_sol_metric_buy(),
        observed_at=datetime(2024, 3, 9, 16, 0, 1, tzinfo=timezone.utc),
        onchain_state={
            "token_decimals": 6,
            "market_cap_sol": Decimal("46.7948957976"),
            "liquidity_sol": Decimal("77.622875424"),
        },
    )

    assert repository.save_entry_snapshot(snapshot) is True

    with get_connection(str(tmp_path / "collector.db")) as connection:
        row = connection.execute(
            "SELECT token_decimals, token_price_sol_at_entry, gross_sol_spent, "
            "fee_sol, tx_fee_sol, token_price_sol_at_entry_gross, "
            "market_cap_sol_at_entry, liquidity_sol_at_entry "
            "FROM entry_snapshots WHERE transaction_signature = ?",
            ("sol-metrics",),
        ).fetchone()

    assert row["token_decimals"] == 6
    assert Decimal(row["token_price_sol_at_entry"]) == snapshot.token_price_sol_at_entry
    assert Decimal(row["gross_sol_spent"]) == snapshot.gross_sol_spent
    assert Decimal(row["fee_sol"]) == snapshot.fee_sol
    assert Decimal(row["tx_fee_sol"]) == snapshot.tx_fee_sol
    assert (
        Decimal(row["token_price_sol_at_entry_gross"])
        == snapshot.token_price_sol_at_entry_gross
    )
    assert Decimal(row["market_cap_sol_at_entry"]) == snapshot.market_cap_sol_at_entry
    assert Decimal(row["liquidity_sol_at_entry"]) == snapshot.liquidity_sol_at_entry
