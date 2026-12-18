import asyncio

import pytest

import app.api.server as api_server
import app.main as main_module
from app.api.collector_supervisor import CollectorSupervisor
from app.collector_lock import (
    CollectorAlreadyRunning,
    CollectorLock,
    is_collector_running,
)
from app.database.repositories import TradeRepository


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def test_collector_lock_detects_second_owner_and_release(tmp_path):
    database = tmp_path / "collector.db"
    lock = CollectorLock(str(database))

    assert lock.acquire() is True
    try:
        assert is_collector_running(str(database)) is True
        second = CollectorLock(str(database))
        assert second.acquire() is False
    finally:
        lock.release()

    assert is_collector_running(str(database)) is False


def test_supervisor_spawns_managed_collector_and_tracks_status(tmp_path):
    database = tmp_path / "collector.db"
    launched = []
    process = FakeProcess()

    def fake_spawn(command, *, cwd, env):
        launched.append((command, cwd, env))
        return process

    supervisor = CollectorSupervisor(
        str(database),
        auto_start=True,
        backfill_on_start=True,
        python_executable="/venv/bin/python",
        spawn=fake_spawn,
        env={"APP_ENV": "test"},
    )

    assert supervisor.status()["state"] == "not_started"
    assert supervisor.ensure_started() == "starting"
    assert len(launched) == 1
    command, cwd, env = launched[0]
    assert command == [
        "/venv/bin/python",
        "-m",
        "app.main",
        "--database",
        str(database),
        "--backfill-on-start",
    ]
    assert cwd.endswith("memecoin-collector")
    assert env == {"APP_ENV": "test"}
    assert supervisor.status() == {
        "state": "starting",
        "running": False,
        "managed": True,
    }

    lock = CollectorLock(str(database))
    assert lock.acquire()
    try:
        assert supervisor.status() == {
            "state": "running",
            "running": True,
            "managed": True,
        }
    finally:
        lock.release()

    process.returncode = 0
    assert supervisor.status() == {
        "state": "stopped",
        "running": False,
        "managed": True,
        "exit_code": 0,
    }


def test_supervisor_detects_existing_external_collector_without_spawning(
    tmp_path,
):
    database = tmp_path / "collector.db"
    launched = []
    lock = CollectorLock(str(database))
    assert lock.acquire()
    try:
        supervisor = CollectorSupervisor(
            str(database),
            auto_start=True,
            spawn=lambda *args, **kwargs: launched.append((args, kwargs)),
        )
        assert supervisor.ensure_started() == "external"
        assert launched == []
        assert supervisor.status() == {
            "state": "external",
            "running": True,
            "managed": False,
        }
        supervisor.stop()
        assert is_collector_running(str(database)) is True
    finally:
        lock.release()


def test_supervisor_disabled_does_not_spawn_and_stops_managed_child(tmp_path):
    database = tmp_path / "collector.db"
    launched = []
    disabled = CollectorSupervisor(
        str(database),
        auto_start=False,
        spawn=lambda *args, **kwargs: launched.append((args, kwargs)),
    )
    assert disabled.ensure_started() == "disabled"
    assert disabled.status() == {
        "state": "disabled",
        "running": False,
        "managed": False,
    }
    assert launched == []

    process = FakeProcess()
    managed = CollectorSupervisor(
        str(database),
        auto_start=True,
        spawn=lambda *args, **kwargs: process,
    )
    assert managed.ensure_started() == "starting"
    managed.stop()
    assert process.terminated is True
    assert process.returncode == -15


def test_wait_for_database_ready_handles_ready_and_exited_children(tmp_path):
    database = tmp_path / "collector.db"
    process = FakeProcess()
    supervisor = CollectorSupervisor(
        str(database), auto_start=True, spawn=lambda *args, **kwargs: process
    )
    assert supervisor.wait_for_database_ready(timeout=0.05) is False

    TradeRepository(str(database))
    assert supervisor.wait_for_database_ready(timeout=1.0) is True

    process.returncode = 1
    other = tmp_path / "other.db"
    dead = CollectorSupervisor(
        str(other), auto_start=True, spawn=lambda *args, **kwargs: process
    )
    assert dead.wait_for_database_ready(timeout=1.0) is False


def test_collector_main_refuses_second_process_for_same_database(tmp_path):
    database = tmp_path / "collector.db"
    lock = CollectorLock(str(database))
    assert lock.acquire()
    try:
        with pytest.raises(CollectorAlreadyRunning):
            asyncio.run(
                main_module.main(str(database), backfill_on_start=True)
            )
    finally:
        lock.release()


def test_api_main_supervises_collector_and_stops_it_on_exit(
    tmp_path, monkeypatch, capsys
):
    database = tmp_path / "collector.db"
    TradeRepository(str(database))
    events = []

    class FakeSupervisor:
        def __init__(self, database_path, *, auto_start, backfill_on_start):
            events.append(("init", database_path, auto_start, backfill_on_start))

        def ensure_started(self):
            events.append(("ensure",))
            return "starting"

        def wait_for_database_ready(self):
            events.append(("wait",))
            return True

        def status(self):
            return {"state": "running"}

        def stop(self):
            events.append(("stop",))

    class FakeServer:
        server_address = ("127.0.0.1", 12345)

        def serve_forever(self):
            events.append(("serve",))
            raise KeyboardInterrupt()

        def server_close(self):
            events.append(("close",))

    def fake_create_server(
        database_path, *, host, port, supervisor=None
    ):
        events.append(("server", database_path, host, port, supervisor))
        return FakeServer()

    monkeypatch.setattr(api_server, "CollectorSupervisor", FakeSupervisor)
    monkeypatch.setattr(api_server, "create_server", fake_create_server)
    monkeypatch.setattr(api_server, "API_AUTO_START_COLLECTOR", True)

    exit_code = api_server.main(
        [
            "--database",
            str(database),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
        ]
    )

    assert exit_code == 0
    assert events[0] == ("init", str(database), True, True)
    assert ("ensure",) in events
    server_events = [event for event in events if event[0] == "server"]
    assert len(server_events) == 1
    _, database_path, host, port, supervisor = server_events[0]
    assert database_path == str(database)
    assert host == "127.0.0.1"
    assert port == 0
    assert isinstance(supervisor, FakeSupervisor)
    assert events[-2:] == [("close",), ("stop",)]
    output = capsys.readouterr().out
    assert "Collector auto-start enabled" in output
