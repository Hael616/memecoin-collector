"""Auto-start and monitor a managed collector process for the dashboard."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from app.collector_lock import is_collector_running
from app.database.connection import get_connection

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class CollectorSupervisor:
    def __init__(
        self,
        database_path: str,
        *,
        auto_start: bool = True,
        backfill_on_start: bool = True,
        python_executable: str | None = None,
        spawn: Callable[..., Any] | None = None,
        env: Mapping[str, str] | None = None,
        poll_interval: float = 0.05,
    ):
        self.database_path = str(database_path)
        self.auto_start = auto_start
        self.backfill_on_start = backfill_on_start
        self.python_executable = python_executable or sys.executable
        self._spawn = spawn or subprocess.Popen
        self._env = dict(os.environ if env is None else env)
        self._poll_interval = poll_interval
        self.process: Any | None = None
        self._start_attempted = False

    def collector_command(self) -> list[str]:
        command = [
            self.python_executable,
            "-m",
            "app.main",
            "--database",
            self.database_path,
        ]
        if self.backfill_on_start:
            command.append("--backfill-on-start")
        return command

    def ensure_started(self) -> str:
        if is_collector_running(self.database_path):
            return "external"
        if not self.auto_start:
            return "disabled"
        if self.process is not None and self.process.poll() is None:
            return "starting"
        self._start_attempted = True
        self.process = self._spawn(
            self.collector_command(),
            cwd=str(PROJECT_ROOT),
            env=self._env,
        )
        return "starting"

    def wait_for_database_ready(
        self, *, timeout: float = 15.0
    ) -> bool:
        """Wait until the managed child exits or the database has core tables."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.process is not None and self.process.poll() is not None:
                return False
            if Path(self.database_path).exists():
                try:
                    with get_connection(
                        self.database_path, read_only=True
                    ) as connection:
                        connection.execute(
                            "SELECT 1 FROM trades LIMIT 1"
                        ).fetchall()
                    return True
                except (sqlite3.Error, FileNotFoundError):
                    pass
            time.sleep(self._poll_interval)
        return False

    def status(self) -> dict[str, Any]:
        process_alive = (
            self.process is not None and self.process.poll() is None
        )
        active = is_collector_running(self.database_path)
        if process_alive:
            state = "running" if active else "starting"
            return {
                "state": state,
                "running": active,
                "managed": True,
            }
        if active:
            return {
                "state": "external",
                "running": True,
                "managed": False,
            }
        if self.process is not None:
            return {
                "state": "stopped",
                "running": False,
                "managed": True,
                "exit_code": getattr(self.process, "returncode", None),
            }
        if not self.auto_start:
            return {
                "state": "disabled",
                "running": False,
                "managed": False,
            }
        if self._start_attempted:
            return {
                "state": "stopped",
                "running": False,
                "managed": False,
            }
        return {
            "state": "not_started",
            "running": False,
            "managed": False,
        }

    def stop(self, *, timeout: float = 10.0) -> None:
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=timeout)
