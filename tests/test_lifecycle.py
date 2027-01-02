"""The CLI owns GLib sources and closes them after its last reader exits."""

from concurrent.futures import ThreadPoolExecutor
import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from driver_lab.venus import service as m


@pytest.fixture
def loop(monkeypatch):
    callbacks = {}
    signals = {}
    ids = iter(range(1, 100))

    def schedule(callback):
        key = next(ids)
        callbacks[key] = callback
        return key

    def register(priority, signum, callback):
        signals[signum] = callback
        return schedule(callback)

    main = Mock()
    api = SimpleNamespace(
        MainLoop=lambda: main,
        unix_signal_add=register,
        timeout_add=lambda interval, callback: schedule(callback),
        idle_add=schedule,
        source_remove=callbacks.pop,
    )
    monkeypatch.setattr(m.lifecycle, "GLib", api)
    return SimpleNamespace(main=main, signals=signals, callbacks=callbacks)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_shutdown_discards_pending_completions_and_all_timers(loop, signum):
    for _ in range(2):
        with m.lifecycle.Lifecycle() as run:
            assert not run.stopping
            run.timer(1000, lambda: True)
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(run.post, lambda: pytest.fail("late worker reply")).result(
                    3
                )
            loop.main.run.side_effect = loop.signals[signum]
            run.run()
            assert run.stopping
            assert len(loop.callbacks) == 4
        assert loop.callbacks == {}
    assert loop.main.quit.call_count == 2


def test_timer_already_ready_at_shutdown_cannot_start_another_read(loop):
    read = Mock(return_value=True)
    with m.lifecycle.Lifecycle() as run:
        timer = run.timer(1000, read)
        loop.signals[signal.SIGTERM]()
        assert not loop.callbacks.pop(timer)()
        read.assert_not_called()
    assert not loop.callbacks


def test_callback_failure_propagates_out_of_glib(loop):
    def fail():
        raise RuntimeError("timer failure")

    with m.lifecycle.Lifecycle() as run:
        timer = run.timer(10, fail)
        loop.main.run.side_effect = loop.callbacks.pop(timer)
        with pytest.raises(RuntimeError, match="timer failure"):
            run.run()
        assert run.stopping
        loop.main.quit.assert_called_once()
    assert loop.callbacks == {}


def test_completed_callbacks_release_handles_and_repeating_timer_is_removed(loop):
    delivered = Mock()
    with m.lifecycle.Lifecycle() as run:
        a = run.timer(1000, lambda: True)
        assert loop.callbacks[a]()
        run.post(delivered)
        assert not loop.callbacks.pop(max(loop.callbacks))()
        delivered.assert_called_once()
        loop.main.run.side_effect = lambda: loop.callbacks.pop(max(loop.callbacks))()
        run.run(100)
        loop.main.quit.assert_called_once()
    assert not loop.callbacks


def fake_device(monkeypatch, host):
    from driver_lab.service import FakeSettingsForService

    settings = FakeSettingsForService()
    settings.values["modbus_host"] = host
    settings.dbus_conn = Mock()
    collector = Mock()
    factory = Mock(return_value=collector)
    monkeypatch.setattr(m, "_configure_logging", lambda: None)
    monkeypatch.setattr(m, "DBusGMainLoop", Mock())
    monkeypatch.setattr(m, "HuaweiSUN2000Settings", lambda: settings)
    monkeypatch.setattr(m.bootstrap, "ModbusDataCollector2000Delux", factory)
    return settings, factory, collector


@pytest.mark.parametrize("host", ["0.0.0.0", "synthetic.invalid"])
def test_termination_during_discovery_never_starts_polling(loop, monkeypatch, host):
    settings, factory, collector = fake_device(monkeypatch, host)
    collector.getStaticData.return_value = None
    serve = Mock()
    monkeypatch.setattr(m, "_serve", serve)
    loop.main.run.side_effect = lambda: loop.signals[signal.SIGTERM]()
    m.main()
    serve.assert_not_called()
    assert factory.call_count == int(host == "synthetic.invalid")
    assert collector.invSun2000.disconnect.call_count == factory.call_count
    settings.dbus_conn.close.assert_called_once()
    assert not loop.callbacks


def test_failure_during_signal_registration_releases_partial_setup(loop, monkeypatch):
    monkeypatch.setattr(
        m.lifecycle.GLib,
        "unix_signal_add",
        Mock(side_effect=[91, RuntimeError("unavailable")]),
    )
    remove = Mock()
    monkeypatch.setattr(m.lifecycle.GLib, "source_remove", remove)
    with pytest.raises(RuntimeError, match="unavailable"):
        with m.lifecycle.Lifecycle():
            pytest.fail("partial setup")
    remove.assert_called_once_with(91)


def test_termination_waits_for_inflight_read_and_drops_its_glib_reply(
    loop, monkeypatch
):
    from threading import Event

    settings, _, device = fake_device(monkeypatch, "synthetic.invalid")
    device.getStaticData.return_value = {"PhaseType": "Three-phase"}
    entered = Event()
    release = Event()
    events = []

    def block():
        entered.set()
        assert release.wait(2)
        events.append("read returned")

    def serve(settings, modbus, identity, reads, run, writer):
        future = reads.submit(block)
        assert entered.wait(2)
        future.add_done_callback(
            lambda done: run.post(lambda: events.append("stale reply"))
        )
        loop.main.run.side_effect = loop.signals[signal.SIGTERM]
        run.run()
        events.append("loop stopped")
        release.set()

    monkeypatch.setattr(m, "_serve", serve)
    device.invSun2000.disconnect.side_effect = lambda: events.append("disconnect")
    settings.dbus_conn.close.side_effect = lambda: events.append("bus closed")
    m.main()
    assert events == ["loop stopped", "read returned", "disconnect", "bus closed"]
    assert not loop.callbacks


def test_poll_worker_waits_for_glib_delivery_before_publishing(loop, tmp_path):
    from concurrent.futures import Future
    from driver_lab.monitoring import monitor

    def immediate(operation):
        future = Future()
        future.set_result(operation())
        return future

    with m.lifecycle.Lifecycle() as run:
        service, _, _, timers = monitor(
            tmp_path, SimpleNamespace(submit=immediate), health=False, post=run.post
        )
        paths = service._dbusservice.paths
        timers.func()
        assert paths["/Diagnostics/SuccessCount"] == 0
        for _ in range(3):
            assert not loop.callbacks.pop(max(loop.callbacks))()
        assert len(loop.callbacks) == 2
        assert paths["/Connected"] == 1
        assert paths["/Ac/Power"] == 14000
        assert paths["/Diagnostics/Shadow/Total/Limit"] == 14000


def test_explicit_failure_status_reaches_the_cli_process():
    import subprocess
    import sys
    from pathlib import Path

    command = """
import sys
from unittest.mock import Mock
from contextlib import nullcontext
sys.path[:0]=['src','tests']
from driver_lab.service import m
m._configure_logging=lambda:None
m.DBusGMainLoop=Mock()
m.HuaweiSUN2000Settings=Mock()
m.lifecycle.Lifecycle=nullcontext
m.bootstrap.discover=lambda *a: (Mock(),{})
def crash(*args):
    raise RuntimeError('simulated main loop outage')
m._serve=crash
m.main()
"""
    child = subprocess.run(
        [sys.executable, "-IB", "-c", command],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert child.returncode == 1
    assert "Error in main loop" in child.stderr
    assert "simulated main loop outage" in child.stderr
