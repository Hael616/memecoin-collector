import asyncio
import json
import logging
from decimal import Decimal

import pytest

from app.observability import (
    StructuredFormatter,
    configure_logging,
    gauges,
    get_logger,
    increment,
    metrics_reporter,
    reset_metrics,
    set_gauge,
    set_wallet_labels,
    snapshot,
    wallet_label,
)


def test_event_logger_attaches_structured_fields(caplog):
    log = get_logger("app.test")
    with caplog.at_level("WARNING"):
        log.warning(
            "observation_skipped",
            wallet="wallet_1",
            mint="mint",
            signature="sig",
            reason="stale_entry",
        )

    record = caplog.records[-1]
    assert record.event == "observation_skipped"
    assert record.fields == {
        "wallet": "wallet_1",
        "mint": "mint",
        "signature": "sig",
        "reason": "stale_entry",
    }


def test_structured_formatter_emits_text_and_json():
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="trade",
        args=(),
        exc_info=None,
    )
    record.event = "trade"
    record.fields = {"wallet": "wallet_1", "sol": Decimal("0.01")}

    text = StructuredFormatter().format(record)
    assert "app.test trade" in text
    assert "wallet=wallet_1" in text
    assert "sol=0.01" in text

    payload = json.loads(StructuredFormatter(json_format=True).format(record))
    assert payload["event"] == "trade"
    assert payload["logger"] == "app.test"
    assert payload["fields"] == {"wallet": "wallet_1", "sol": "0.01"}


def test_configure_logging_adds_one_handler():
    root = logging.getLogger()
    previous_level = root.level
    noisy_loggers = ("httpx", "httpcore", "urllib3", "websockets")
    previous_noisy = {
        name: logging.getLogger(name).level for name in noisy_loggers
    }
    try:
        configure_logging(level="DEBUG", log_format="text")
        configure_logging(level="DEBUG", log_format="text")
        handlers = [
            handler
            for handler in root.handlers
            if getattr(handler, "_memecoin_collector_handler", False)
        ]
        assert len(handlers) == 1
        for name in noisy_loggers:
            assert logging.getLogger(name).level >= logging.WARNING
    finally:
        for handler in list(root.handlers):
            if getattr(handler, "_memecoin_collector_handler", False):
                root.removeHandler(handler)
        root.setLevel(previous_level)
        for name, level in previous_noisy.items():
            logging.getLogger(name).setLevel(level)


def test_counters_snapshot_and_reset():
    reset_metrics()
    increment("trades_parsed", side="buy")
    increment("trades_parsed", side="buy")
    increment("trades_parsed", side="sell")
    increment("rpc_retries")

    assert snapshot() == {
        "rpc_retries": 1,
        "trades_parsed{side=buy}": 2,
        "trades_parsed{side=sell}": 1,
    }

    reset_metrics()
    assert snapshot() == {}


def test_gauges_track_current_values():
    reset_metrics()
    set_gauge("signature_queue_depth", 3)
    assert gauges() == {"signature_queue_depth": 3}
    set_gauge("signature_queue_depth", 0)
    assert gauges() == {"signature_queue_depth": 0}
    reset_metrics()
    assert gauges() == {}


def test_wallet_labels_are_stable_and_hide_addresses():
    set_wallet_labels(("address-a", "address-b"))
    assert wallet_label("address-a") == "wallet_1"
    assert wallet_label("address-b") == "wallet_2"
    assert wallet_label("unknown") == "wallet_other"
    set_wallet_labels(())


def test_metrics_reporter_logs_a_summary(caplog):
    reset_metrics()
    increment("trades_parsed", side="buy")
    calls = 0

    async def fake_sleep(_seconds):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise asyncio.CancelledError

    with caplog.at_level("INFO"):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(metrics_reporter(1, sleep=fake_sleep))

    record = next(
        item
        for item in caplog.records
        if getattr(item, "event", None) == "metrics_summary"
    )
    assert record.fields["counters"] == {"trades_parsed{side=buy}": 1}
