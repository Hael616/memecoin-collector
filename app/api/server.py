"""Stdlib-only read-only HTTP server for reports and the static dashboard."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from app.api.service import (
    ApiError,
    NotFoundError,
    ReportService,
    build_backtest_config,
)
from app.config import API_HOST, API_PORT, DATABASE_PATH

STATIC_DIR = Path(__file__).resolve().parent / "static"
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
}


class ApiHandler(BaseHTTPRequestHandler):
    service: ReportService
    static_dir: Path = STATIC_DIR
    server_version = "MemecoinCollectorAPI/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Keep access logs quiet; request paths can contain local selectors."""
        return

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        send_body: bool = True,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        if send_body and body:
            self.wfile.write(body)

    def _send_json(
        self,
        status: int,
        payload: Any,
        *,
        send_body: bool = True,
    ) -> None:
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            send_body=send_body,
        )

    def _method_not_allowed(self) -> None:
        self._send_json(
            405,
            {
                "error": "method_not_allowed",
                "message": "This API is read-only; use GET.",
            },
        )

    def do_POST(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_allowed()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle_get(send_body=False)

    def do_GET(self) -> None:  # noqa: N802
        self._handle_get(send_body=True)

    def _serve_static(
        self, relative: str, *, send_body: bool = True
    ) -> bool:
        if not relative or "/" in relative or "\\" in relative:
            return False
        candidate = (self.static_dir / relative).resolve()
        if candidate.parent != self.static_dir.resolve():
            return False
        content_type = _CONTENT_TYPES.get(candidate.suffix)
        if content_type is None or not candidate.is_file():
            return False
        body = candidate.read_bytes()
        self._send_bytes(
            200, body, content_type, send_body=send_body
        )
        return True

    def _handle_get(self, *, send_body: bool = True) -> None:
        split = urlsplit(self.path)
        path = unquote(split.path)
        query = {
            key: values[0] if values else ""
            for key, values in parse_qs(
                split.query, keep_blank_values=True
            ).items()
        }
        try:
            if path in {"/", "/index.html"}:
                if not self._serve_static("index.html", send_body=send_body):
                    raise NotFoundError("Dashboard asset not found")
                return
            if path.startswith("/static/"):
                if not self._serve_static(
                    path[len("/static/") :], send_body=send_body
                ):
                    raise NotFoundError("Dashboard asset not found")
                return
            if path == "/api/health":
                payload = self.service.health()
            elif path == "/api/wallets":
                payload = {"wallets": self.service.wallet_labels()}
            elif path == "/api/wallet-table":
                payload = {"rows": self.service.wallet_table()}
            elif path == "/api/positions":
                payload = self.service.positions(query.get("wallet") or None)
            elif path == "/api/post-entry":
                payload = self.service.post_entry(query.get("wallet") or None)
            elif path == "/api/backtest":
                config = build_backtest_config(query)
                payload = self.service.backtest(
                    query.get("wallet") or None, config=config
                )
            else:
                parts = [part for part in path.split("/") if part]
                if (
                    len(parts) == 4
                    and parts[0] == "api"
                    and parts[1] == "wallets"
                    and parts[3] == "performance"
                ):
                    payload = self.service.performance(parts[2])
                elif (
                    len(parts) == 4
                    and parts[0] == "api"
                    and parts[1] == "wallets"
                    and parts[3] == "intelligence"
                ):
                    payload = self.service.intelligence(parts[2])
                else:
                    raise NotFoundError("Endpoint not found")
            self._send_json(200, payload, send_body=send_body)
        except ApiError as error:
            self._send_json(
                error.status,
                {"error": error.code, "message": error.message},
                send_body=send_body,
            )
        except (sqlite3.Error, FileNotFoundError):
            self._send_json(
                503,
                {
                    "error": "database_unavailable",
                    "message": "Collector database is unavailable or not migrated.",
                },
                send_body=send_body,
            )
        except Exception:
            self._send_json(
                500,
                {"error": "internal_error", "message": "Request failed."},
                send_body=send_body,
            )


def create_server(
    database_path: str,
    *,
    host: str = API_HOST,
    port: int = API_PORT,
    static_dir: Path | None = None,
) -> ThreadingHTTPServer:
    """Create a bound read-only API server; useful for tests and CLI."""
    service = ReportService(database_path)

    class BoundHandler(ApiHandler):
        pass

    BoundHandler.service = service
    BoundHandler.static_dir = static_dir or STATIC_DIR
    server = ThreadingHTTPServer((host, port), BoundHandler)
    server.daemon_threads = True
    server.service = service  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Serve the read-only reports API and static dashboard."
    )
    parser.add_argument(
        "--database",
        default=DATABASE_PATH,
        help="Collector SQLite database (default: configured DATABASE_PATH).",
    )
    parser.add_argument(
        "--host",
        default=API_HOST,
        help="Bind host (default: 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=API_PORT,
        help="Bind port (default: 8080).",
    )
    args = parser.parse_args(argv)
    try:
        server = create_server(
            args.database, host=args.host, port=args.port
        )
    except (FileNotFoundError, OSError) as error:
        print(f"API failed to start: {error}", file=sys.stderr)
        return 1
    host, port = server.server_address[:2]
    print(f"Read-only API and dashboard listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
