"""Venus service worker behavior."""

import types
from unittest.mock import MagicMock, Mock
import pytest
from driver_lab.bus import FakeDBus
from driver_lab.service import (
    FakeConnectorForService,
    FakeSettingsForService,
    SpyTimeout,
    m,
)


def test_worker_delivers_meter_failure_on_main_loop_then_resumes(monkeypatch):
    from concurrent.futures import Future

    queue = []
    worker = []

    def submit(operation):
        future = Future()
        worker.append((future, operation))
        return future

    def run_worker():
        future, action = worker.pop(0)
        try:
            future.set_result(action())
        except Exception as exc:
            future.set_exception(exc)

    monkeypatch.setattr(
        m.GLib, "idle_add", lambda cb, arg: queue.append((cb, arg)), raising=False
    )
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, shadow_mode=1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=lambda *a: None)
    settings.dbus_conn = types.SimpleNamespace(call_async=lambda: None)

    class Reader:
        signals = frozenset()
        snapshot = (1, {})

        def __init__(self, bus):
            pass

        def poll(self, callback):
            raise RuntimeError("GX offline")

    monkeypatch.setattr(
        "dbus_huaweisun2000_pvinverter.diagnostics.VictronReader", Reader
    )
    service = m.DbusSun2000Service(
        "test.worker",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeDBus,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    assert service.diagnostics.reader.snapshot is None
    assert [ms for ms, _ in timer.calls] == [2000, 1000, 1000]
    service.diagnostics.meter.poll = Mock(side_effect=TimeoutError("meter offline"))
    paths = service._dbusservice.paths
    service._update()
    run_worker()
    assert paths["/UpdateIndex"] == 0
    cb, arg = queue.pop()
    cb(arg)
    assert paths["/UpdateIndex"] == 1
    assert timer.called == 3
    run_worker()
    cb, arg = queue.pop()
    cb(arg)
    assert paths["/Diagnostics/Shadow/State"] == "read-error"
    assert paths["/Connected"] == 1
    assert timer.called == 4
    assert 100 <= timer.ms <= 1000
    assert not worker and not queue


def test_reentered_timeout_cannot_queue_a_second_poll_before_probe_finishes(
    monkeypatch,
):
    from concurrent.futures import Future

    work = []
    replies = []

    def submit(operation):
        future = Future()
        work.append((operation, future))
        return future

    def respond():
        operation, future = work.pop()
        future.set_result(operation())
        callback, result = replies.pop()
        callback(result)

    monkeypatch.setattr(
        m.GLib, "idle_add", lambda cb, arg: replies.append((cb, arg)), raising=False
    )
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, power_probe=1)
    connector = FakeConnectorForService()
    connector.getData = lambda: {
        "/Ac/Power": 1800,
        "/Diagnostics/DeviceStatus": 512,
        "/Ac/MaxPower": 30000,
    }
    connector.invSun2000 = types.SimpleNamespace(
        read_range=lambda addr, **kw: bytes(kw["quantity"] * 2)
    )
    service = m.DbusSun2000Service(
        "test.overlap",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeDBus,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    assert timer.func() is False
    for _ in range(3):  # PV, meter, then the readiness probe
        assert service._update() is False
        assert len(work) == 1
        assert timer.called == 2
        respond()
    assert not work and not replies
    assert timer.called == 3
    assert service._dbusservice.paths["/UpdateIndex"] == 1
    assert timer.func() is False
    assert len(work) == 1


def test_worker_rejection_cannot_permanently_wedge_the_cycle(monkeypatch):
    from concurrent.futures import Future

    pending = []

    def submit(operation):
        if not pending:
            pending.append("retry")
            raise RuntimeError("worker unavailable")
        result = Future()
        result.set_result(operation())
        return result

    monkeypatch.setattr(m.GLib, "idle_add", lambda fn, *args: fn(*args), raising=False)
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(power_probe=1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=Mock())
    service = m.DbusSun2000Service(
        "test.rejected",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeDBus,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    timer.func()
    assert service._dbusservice.paths["/Connected"] == 0
    assert timer.called == 3 and timer.ms == 5000
    timer.func()
    assert service._dbusservice.paths["/Connected"] == 1
    assert timer.called == 4
    assert connector.calls == 1


def test_main_loop_failure_releases_worker_and_logs_the_original_error(
    monkeypatch, caplog
):
    import threading

    workers = []

    def fail_loop(settings, modbus, identity, pool, run, writer):
        workers.append(pool.submit(threading.current_thread).result(timeout=5))
        raise RuntimeError("simulated GLib failure")

    monkeypatch.setattr(m, "_configure_logging", lambda: None)
    monkeypatch.setattr(m, "DBusGMainLoop", lambda **kwargs: None)
    settings = FakeSettingsForService()
    settings.dbus_conn = Mock()
    monkeypatch.setattr(m, "HuaweiSUN2000Settings", lambda: settings)
    lifecycle = MagicMock()
    lifecycle.return_value.__enter__.return_value.stopping = False
    lifecycle.return_value.__enter__.return_value.managed = False
    monkeypatch.setattr(m.lifecycle, "Lifecycle", lifecycle)
    monkeypatch.setattr(
        m.bootstrap,
        "discover",
        lambda settings, run, stack: (
            FakeConnectorForService(),
            {},
            stack.enter_context(m.bootstrap.DeviceWorker(Mock())),
        ),
    )
    monkeypatch.setattr(m, "_serve", fail_loop)
    with pytest.raises(SystemExit) as status:
        m.main()
    assert status.value.code == 1
    assert len(workers) == 1
    assert not workers[0].is_alive()
    assert "Error in main loop" in caplog.text
    assert "simulated GLib failure" in caplog.text
