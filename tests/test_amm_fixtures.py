import json
from pathlib import Path

import pytest

from app.config import WALLET_ADDRESSES
from app.detection.sol_parser import get_trade_summary

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture(name: str) -> tuple[str, dict]:
    payload = json.loads((FIXTURES / name).read_text())
    return payload["wallet"], payload["transaction"]


def test_real_jupiter_wsol_buy_fixture():
    wallet, transaction = load_fixture("amm_wsol_jupiter_buy.json")

    summary = get_trade_summary(
        transaction, wallet, signature="fixture-buy"
    )

    assert summary is not None
    assert summary["side"] == "buy"
    assert summary["gross_sol"] == pytest.approx(5.894692482)
    assert summary["fee_sol"] == pytest.approx(0.027071921)
    assert summary["net_sol"] == pytest.approx(5.867620561)
    assert summary["sol_amount"] == pytest.approx(5.867620561)


def test_real_jupiter_wsol_sell_fixture():
    wallet, transaction = load_fixture("amm_wsol_jupiter_sell.json")

    summary = get_trade_summary(
        transaction, wallet, signature="fixture-sell"
    )

    assert summary is not None
    assert summary["side"] == "sell"
    assert summary["gross_sol"] == pytest.approx(4.948906527)
    assert summary["fee_sol"] == pytest.approx(0.023194492)
    assert summary["net_sol"] == pytest.approx(4.925712035)
    assert summary["sol_amount"] == pytest.approx(4.948906527)


def test_fixtures_do_not_contain_configured_wallets():
    for path in FIXTURES.glob("*.json"):
        text = path.read_text()
        for wallet in WALLET_ADDRESSES:
            assert wallet not in text
