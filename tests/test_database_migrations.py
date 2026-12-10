import sqlite3
from decimal import Decimal
from pathlib import Path

from app.database.connection import get_connection
from app.database.repositories import TradeRepository
from app.models.trade import Trade


def _legacy_database(path: Path) -> str:
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE trades (
            signature TEXT PRIMARY KEY,
            timestamp INTEGER,
            timestamp_human TEXT,
            wallet TEXT NOT NULL,
            side TEXT NOT NULL,
            mint TEXT NOT NULL,
            sol_amount REAL NOT NULL,
            token_amount REAL NOT NULL,
            program TEXT NOT NULL,
            latency_json TEXT NOT NULL
        );
        INSERT INTO trades (
            signature, timestamp, wallet, side, mint,
            sol_amount, token_amount, program, latency_json
        ) VALUES (
            'legacy', 1710000000, 'wallet', 'buy', 'mint',
            0.01, 100.0, 'pump.fun', '{}'
        );
    """)
    connection.commit()
    connection.close()
    return str(path)


def test_legacy_real_trade_amounts_are_migrated_to_text(tmp_path: Path):
    database = _legacy_database(tmp_path / "legacy.db")

    repository = TradeRepository(database)

    with get_connection(database) as connection:
        columns = {
            row["name"]: row["type"]
            for row in connection.execute("PRAGMA table_info(trades)")
        }
        row = connection.execute(
            "SELECT sol_amount, token_amount, gross_sol FROM trades"
        ).fetchone()

    assert columns["sol_amount"] == "TEXT"
    assert columns["token_amount"] == "TEXT"
    assert columns["gross_sol"] == "TEXT"
    assert row["sol_amount"] == "0.01"
    assert row["token_amount"] == "100.0"
    assert row["gross_sol"] is None

    trade = repository.get_trades()[0]
    assert trade.sol_amount == Decimal("0.01")
    assert trade.token_amount == Decimal("100.0")


def test_new_trade_amounts_are_stored_as_text(tmp_path: Path):
    database = str(tmp_path / "collector.db")
    repository = TradeRepository(database)
    repository.save_trade(
        Trade(
            signature="sig",
            timestamp=1710000000,
            wallet="wallet",
            side="buy",
            mint="mint",
            sol_amount=Decimal("0.01"),
            token_amount=Decimal("27353.737237"),
            gross_sol=Decimal("0.01"),
            fee_sol=Decimal("0.000123458"),
            net_sol=Decimal("0.009876542"),
            tx_fee_sol=Decimal("0.000045"),
        )
    )

    with get_connection(database) as connection:
        row = connection.execute(
            "SELECT typeof(sol_amount), sol_amount, typeof(gross_sol), gross_sol "
            "FROM trades"
        ).fetchone()

    assert row["typeof(sol_amount)"] == "text"
    assert row["sol_amount"] == "0.01"
    assert row["typeof(gross_sol)"] == "text"
    assert row["gross_sol"] == "0.01"
