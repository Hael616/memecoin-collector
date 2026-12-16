from pathlib import Path

from app.demo import build_demo_report, demo_wallets, main

FIXTURE_DB = Path(__file__).parent.parent / "fixtures" / "demo_collector.db"
REQUIRED_SECTIONS = (
    "## Wallet table",
    "## Wallet performance",
    "## Positions",
    "## Intelligence",
    "## Post-entry performance",
    "## Backtest",
)


def test_demo_fixture_exists_and_has_two_synthetic_wallets():
    assert FIXTURE_DB.exists()
    assert demo_wallets(str(FIXTURE_DB)) == (
        "demo-wallet-a",
        "demo-wallet-b",
    )


def test_demo_report_contains_all_sections_and_hides_wallet_addresses():
    report = build_demo_report(str(FIXTURE_DB))

    for section in REQUIRED_SECTIONS:
        assert section in report
    assert "wallet_1" in report
    assert "wallet_2" in report
    assert "Fixture database" in report
    assert "demo-wallet-a" not in report
    assert "demo-wallet-b" not in report
    assert "Multi-venue round trips: 1 (curve -> pool: 1)" in report
    assert "pump.fun -> pump_amm" in report


def test_demo_report_works_on_a_read_only_fixture(tmp_path):
    read_only = tmp_path / "demo.db"
    read_only.write_bytes(FIXTURE_DB.read_bytes())
    read_only.chmod(0o444)

    report = build_demo_report(str(read_only))

    assert "## Positions" in report
    assert "## Backtest" in report


def test_demo_cli_writes_output_directory(tmp_path, capsys):
    output = tmp_path / "reports"
    exit_code = main(
        ["--database", str(FIXTURE_DB), "--output-dir", str(output)]
    )

    assert exit_code == 0
    path = output / "all_reports.md"
    assert path.exists()
    assert str(path) in capsys.readouterr().out
    text = path.read_text()
    assert "## Backtest" in text
    assert "demo-wallet-a" not in text
