import hashlib
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from app.api.server import create_server, main
from app.api.service import BadRequestError, build_backtest_config
from app.database.connection import get_connection
from app.database.repositories import TradeRepository

FIXTURE_DB = Path(__file__).parent.parent / "fixtures" / "demo_collector.db"
RAW_WALLETS = ("demo-wallet-a", "demo-wallet-b")


@contextmanager
def running_api(database_path: Path, supervisor=None):
    server = create_server(
        str(database_path),
        host="127.0.0.1",
        port=0,
        supervisor=supervisor,
    )
    thread = threading.Thread(
        target=server.serve_forever, daemon=True
    )
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def copy_fixture(tmp_path: Path, *, read_only: bool = False) -> Path:
    database = tmp_path / "collector.db"
    shutil.copyfile(FIXTURE_DB, database)
    if read_only:
        database.chmod(0o444)
    return database


def test_read_only_connection_rejects_writes_and_missing_database(tmp_path: Path):
    database = copy_fixture(tmp_path)
    with get_connection(str(database), read_only=True) as connection:
        with pytest.raises(sqlite3.OperationalError):
            connection.execute("CREATE TABLE should_fail (id INTEGER)")

    with pytest.raises(FileNotFoundError):
        get_connection(str(tmp_path / "missing.db"), read_only=True)
    with pytest.raises(FileNotFoundError):
        TradeRepository(str(tmp_path / "missing.db"), read_only=True)


def test_health_wallets_table_and_dashboard_assets(tmp_path: Path):
    database = copy_fixture(tmp_path, read_only=True)
    with running_api(database) as base_url:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}

            collector = client.get("/api/collector")
            assert collector.status_code == 200
            assert collector.json() == {
                "state": "not_managed",
                "running": False,
                "managed": False,
            }

            wallets = client.get("/api/wallets")
            assert wallets.status_code == 200
            assert wallets.json() == {"wallets": ["wallet_1", "wallet_2"]}

            table = client.get("/api/wallet-table")
            assert table.status_code == 200
            rows = table.json()["rows"]
            assert [row["wallet"] for row in rows] == [
                "wallet_1",
                "wallet_2",
            ]
            assert rows[0]["round_trips"] > 0

            dashboard = client.get("/")
            assert dashboard.status_code == 200
            assert "text/html" in dashboard.headers["content-type"]
            assert "Memecoin Collector" in dashboard.text
            assert "wallet_1" in dashboard.text
            assert "collector-status" in dashboard.text

            styles = client.get("/static/styles.css")
            assert styles.status_code == 200
            assert "text/css" in styles.headers["content-type"]

            script = client.get("/static/app.js")
            assert script.status_code == 200
            assert "javascript" in script.headers["content-type"]
            assert "/api/wallet-table" in script.text
            assert "/api/collector" in script.text
            assert "refreshLiveData" in script.text
            for raw_wallet in RAW_WALLETS:
                assert raw_wallet not in dashboard.text
                assert raw_wallet not in script.text


def test_wallet_reports_positions_and_post_entry_are_labeled(tmp_path: Path):
    database = copy_fixture(tmp_path, read_only=True)
    with running_api(database) as base_url:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            performance = client.get("/api/wallets/wallet_1/performance")
            assert performance.status_code == 200
            performance_payload = performance.json()
            assert performance_payload["wallet"] == "wallet_1"
            assert "realized_pnl_sol" in performance_payload
            assert performance_payload["mints"]

            intelligence = client.get("/api/wallets/wallet_2/intelligence")
            assert intelligence.status_code == 200
            intelligence_payload = intelligence.json()
            assert intelligence_payload["wallet"] == "wallet_2"
            assert intelligence_payload["curve_to_pool_round_trips"] == 1

            positions = client.get("/api/positions")
            assert positions.status_code == 200
            positions_payload = positions.json()
            assert positions_payload["multi_venue_positions"] == 1
            assert positions_payload["curve_to_pool_positions"] == 1
            assert {row["wallet"] for row in positions_payload["rows"]} <= {
                "wallet_1",
                "wallet_2",
            }

            filtered = client.get(
                "/api/positions", params={"wallet": "wallet_2"}
            )
            assert filtered.status_code == 200
            filtered_payload = filtered.json()
            assert filtered_payload["wallet"] == "wallet_2"
            assert filtered_payload["rows"]
            assert {row["wallet"] for row in filtered_payload["rows"]} == {
                "wallet_2"
            }

            post_entry = client.get(
                "/api/post-entry", params={"wallet": "wallet_1"}
            )
            assert post_entry.status_code == 200
            post_entry_payload = post_entry.json()
            assert post_entry_payload["wallet"] == "wallet_1"
            assert post_entry_payload["entries"] > 0
            assert "horizons" in post_entry_payload

            bodies = [
                performance.text,
                intelligence.text,
                positions.text,
                filtered.text,
                post_entry.text,
            ]
            for raw_wallet in RAW_WALLETS:
                assert all(raw_wallet not in body for body in bodies)


def test_backtest_endpoint_parses_config_and_keeps_labels(tmp_path: Path):
    database = copy_fixture(tmp_path, read_only=True)
    with running_api(database) as base_url:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            response = client.get(
                "/api/backtest",
                params={
                    "wallet": "wallet_1",
                    "fee_bps": "0",
                    "slippage_bps": "0",
                    "take_profit_pct": "none",
                    "require_graduated": "no",
                },
            )
            assert response.status_code == 200
            payload = response.json()
            assert payload["config"]["fee_bps"] == "0"
            assert payload["config"]["slippage_bps"] == "0"
            assert payload["config"]["take_profit_pct"] is None
            assert payload["config"]["require_graduated"] is False
            assert payload["entries"] > 0
            assert {trade["wallet"] for trade in payload["per_trade"]} <= {
                "wallet_1"
            }

            all_wallets = client.get("/api/backtest")
            assert all_wallets.status_code == 200
            labels = {
                trade["wallet"]
                for trade in all_wallets.json()["per_trade"]
            }
            assert labels <= {"wallet_1", "wallet_2"}
            for raw_wallet in RAW_WALLETS:
                assert raw_wallet not in response.text
                assert raw_wallet not in all_wallets.text


def test_backtest_config_defaults_and_validation():
    config = build_backtest_config({})
    assert config.fee_bps == Decimal("100")
    assert config.position_sol == Decimal("1")
    assert config.take_profit_pct == Decimal("50")
    assert config.require_graduated is None

    with pytest.raises(BadRequestError, match="Invalid fee_bps"):
        build_backtest_config({"fee_bps": "abc"})
    with pytest.raises(BadRequestError, match="Invalid position_sol"):
        build_backtest_config({"position_sol": "0"})
    with pytest.raises(BadRequestError, match="Invalid max_holding_seconds"):
        build_backtest_config({"max_holding_seconds": "0"})
    with pytest.raises(BadRequestError, match="Invalid require_graduated"):
        build_backtest_config({"require_graduated": "maybe"})


def test_errors_methods_static_guard_and_unchanged_database(tmp_path: Path):
    database = copy_fixture(tmp_path)
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    with running_api(database) as base_url:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            unknown = client.get("/api/wallets/wallet_999/performance")
            assert unknown.status_code == 404
            assert unknown.json()["error"] == "not_found"

            raw_lookup = client.get(
                f"/api/wallets/{RAW_WALLETS[0]}/performance"
            )
            assert raw_lookup.status_code == 404
            assert RAW_WALLETS[0] not in raw_lookup.text

            bad_position_wallet = client.get(
                "/api/positions", params={"wallet": "wallet_999"}
            )
            assert bad_position_wallet.status_code == 404

            bad_backtest = client.get(
                "/api/backtest", params={"fee_bps": "-1"}
            )
            assert bad_backtest.status_code == 400
            assert bad_backtest.json()["error"] == "bad_request"

            missing = client.get("/api/does-not-exist")
            assert missing.status_code == 404

            post = client.post("/api/health")
            assert post.status_code == 405
            assert post.json()["error"] == "method_not_allowed"

            traversal = client.get("/static/..%2Fserver.py")
            assert traversal.status_code == 404

    after = hashlib.sha256(database.read_bytes()).hexdigest()
    assert after == before


def test_report_service_and_cli_failure(tmp_path: Path, capsys):
    database = copy_fixture(tmp_path, read_only=True)
    with running_api(database) as base_url:
        with httpx.Client(base_url=base_url, timeout=10.0) as client:
            for label in ("wallet_1", "wallet_2"):
                assert client.get(f"/api/wallets/{label}/performance").status_code == 200
                assert client.get(f"/api/wallets/{label}/intelligence").status_code == 200

    missing = tmp_path / "missing.db"
    exit_code = main(
        [
            "--database",
            str(missing),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--no-auto-start",
        ]
    )
    assert exit_code == 1
    assert "API failed to start" in capsys.readouterr().err
