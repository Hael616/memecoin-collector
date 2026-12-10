from decimal import Decimal
from pathlib import Path

from app.analytics.wallet_table import WalletRow, build_rows, format_tables


def sample_row() -> WalletRow:
    return WalletRow(
        label="wallet_1",
        buys=12,
        sells=11,
        round_trips=10,
        wins=6,
        losses=4,
        pnl_sol=Decimal("0.001234567"),
        pnl_pct=Decimal("2.50"),
        open_positions=1,
        unmatched_sells=1,
        entries=12,
        priced_entries=10,
        complete_windows=7,
        final_mean_pct=Decimal("-1.20"),
        final_median_pct=Decimal("-0.50"),
        mfe_mean_pct=Decimal("4.00"),
        mae_mean_pct=Decimal("-8.00"),
        post_win_rate_pct=Decimal("40.00"),
        exited_before_window=4,
    )


def test_format_tables_contains_both_sections():
    text = format_tables([sample_row()])

    assert "| Wallet | Buys | Sells |" in text
    assert "| Wallet | Entries | Priced |" in text
    assert "| wallet_1 | 12 | 11 | 10 | 6/4 |" in text
    assert "+0.001234567" in text
    assert "+2.50%" in text
    assert "| wallet_1 | 12 | 10 | 7 | -1.20% |" in text


def test_row_dict_exposes_only_the_label():
    payload = sample_row().to_dict()

    assert payload["wallet"] == "wallet_1"
    assert "wallet_address" not in payload
    assert payload["realized_pnl_sol"] == "0.001234567"


def test_build_rows_for_wallets_without_trades(tmp_path: Path):
    database = str(tmp_path / "collector.db")

    rows = build_rows(database, wallets=("wallet-a", "wallet-b"))

    assert [row.label for row in rows] == ["wallet_1", "wallet_2"]
    assert all(row.buys == 0 for row in rows)
    assert all(row.entries == 0 for row in rows)
    assert all(row.final_mean_pct is None for row in rows)
