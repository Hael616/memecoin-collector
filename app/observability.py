"""Structured logging, wallet labels, and in-process counters.

Operational code emits events through ``get_logger(__name__)`` so each record
carries a machine-readable event name and fields instead of a formatted string.
The default text formatter prints ``event key=value``; ``LOG_FORMAT=json`` emits
one JSON object per line for log collectors.

Counters are intentionally process-local. A periodic ``metrics_summary`` line is
enough to observe a long collection run without adding a metrics dependency.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.config import LOG_FORMAT, LOG_LEVEL

_HANDLER_MARKER = "_memecoin_collector_handler"
_counters: Counter[str] = Counter()
_gauges: dict[str, float] = {}
_wallet_labels: dict[str, str] = {}


def _format_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, default=str, sort_keys=True)
    if isinstance(value, (str, int, float, bool)):
        text = str(value)
        if any(character.isspace() for character in text) or "=" in text:
            return json.dumps(text)
        return text
    return json.dumps(str(value))


class StructuredFormatter(logging.Formatter):
    def __init__(self, *, json_format: bool = False):
        super().__init__()
        self.json_format = json_format

    def format(self, record: logging.LogRecord) -> str:
        event = getattr(record, "event", record.getMessage())
        fields = getattr(record, "fields", {}) or {}
        timestamp = datetime.fromtimestamp(
            record.created, tz=timezone.utc
        ).isoformat()
        if self.json_format:
            payload: dict[str, Any] = {
                "ts": timestamp,
                "level": record.levelname,
                "logger": record.name,
                "event": event,
                "fields": fields,
            }
            if record.exc_info:
                payload["exception"] = self.formatException(record.exc_info)
            return json.dumps(payload, default=str, sort_keys=True)

        parts = [timestamp, record.levelname, record.name, str(event)]
        for key, value in fields.items():
            parts.append(f"{key}={_format_value(value)}")
        if record.exc_info:
            parts.append(
                "exception=" + json.dumps(self.formatException(record.exc_info))
            )
        return " ".join(parts)


class EventLogger:
    """Thin wrapper that attaches an event name and structured fields."""

    def __init__(self, name: str):
        self._logger = logging.getLogger(name)

    def _emit(self, level: int, event: str, fields: dict[str, Any]) -> None:
        self._logger.log(
            level,
            event,
            extra={"event": event, "fields": fields},
        )

    def debug(self, event: str, **fields: Any) -> None:
        self._emit(logging.DEBUG, event, fields)

    def info(self, event: str, **fields: Any) -> None:
        self._emit(logging.INFO, event, fields)

    def warning(self, event: str, **fields: Any) -> None:
        self._emit(logging.WARNING, event, fields)

    def error(self, event: str, **fields: Any) -> None:
        self._emit(logging.ERROR, event, fields)

    def exception(self, event: str, **fields: Any) -> None:
        self._logger.exception(
            event, extra={"event": event, "fields": fields}
        )


def get_logger(name: str) -> EventLogger:
    return EventLogger(name)


def configure_logging(
    *,
    level: str | None = None,
    log_format: str | None = None,
) -> None:
    """Configure the root logger once for the collector process."""
    resolved_level = (level or LOG_LEVEL or "INFO").upper()
    resolved_format = (log_format or LOG_FORMAT or "text").strip().lower()
    if resolved_format not in {"text", "json"}:
        resolved_format = "text"

    root = logging.getLogger()
    root.setLevel(getattr(logging, resolved_level, logging.INFO))
    # Third-party HTTP clients log full request URLs at INFO, which can include
    # provider API keys in query strings. Keep them quiet regardless of level.
    for noisy in ("httpx", "httpcore", "urllib3", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    handler = next(
        (
            candidate
            for candidate in root.handlers
            if getattr(candidate, _HANDLER_MARKER, False)
        ),
        None,
    )
    if handler is None:
        handler = logging.StreamHandler()
        setattr(handler, _HANDLER_MARKER, True)
        root.addHandler(handler)
    handler.setFormatter(StructuredFormatter(json_format=resolved_format == "json"))


def increment(name: str, **labels: Any) -> None:
    """Increment a named counter, optionally partitioned by labels."""
    if labels:
        label_text = ",".join(
            f"{key}={value}" for key, value in sorted(labels.items())
        )
        key = f"{name}{{{label_text}}}"
    else:
        key = name
    _counters[key] += 1


def snapshot() -> dict[str, int]:
    return dict(sorted(_counters.items()))


def set_gauge(name: str, value: float) -> None:
    _gauges[name] = value


def gauges() -> dict[str, float]:
    return dict(sorted(_gauges.items()))


def reset_metrics() -> None:
    _counters.clear()
    _gauges.clear()


def set_wallet_labels(wallets: Sequence[str]) -> None:
    global _wallet_labels
    _wallet_labels = {
        wallet: f"wallet_{index}"
        for index, wallet in enumerate(wallets, start=1)
    }


def wallet_label(wallet: str) -> str:
    return _wallet_labels.get(wallet, "wallet_other")


async def metrics_reporter(
    interval_seconds: float, *, sleep=asyncio.sleep
) -> None:
    """Log a periodic counter and gauge summary until cancelled."""
    reporter = get_logger("app.metrics")
    while True:
        await sleep(interval_seconds)
        reporter.info(
            "metrics_summary", counters=snapshot(), gauges=gauges()
        )
