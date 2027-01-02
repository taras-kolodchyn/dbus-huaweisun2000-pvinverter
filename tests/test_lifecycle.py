"""The CLI owns GLib sources and closes them after its last reader exits."""

from concurrent.futures import Future, ThreadPoolExecutor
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
    device.getStaticData.return_value = dict(
        SN="A01", Model="M3", PhaseType="Three-phase"
    )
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

    def drive():
        import time

        time.sleep(0.001)
        loop.callbacks.pop(max(loop.callbacks))()

    loop.main.run.side_effect = drive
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
from unittest.mock import MagicMock, Mock
sys.path[:0]=['src','tests']
from driver_lab.service import m
m._configure_logging=lambda:None
m.DBusGMainLoop=Mock()
m.HuaweiSUN2000Settings=Mock()
m.lifecycle.Lifecycle=MagicMock()
m.lifecycle.Lifecycle.return_value.__enter__.return_value.stopping=False
m.lifecycle.Lifecycle.return_value.__enter__.return_value.managed=False
m.bootstrap.discover=lambda *a: (Mock(),{},Mock())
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


def test_restart_quiesces_late_callbacks_even_after_exit(loop):
    with m.lifecycle.Lifecycle() as run:
        run.request_stop()
        run.request_stop()
        run.run(100)
        loop.main.run.assert_not_called()
        loop.main.quit.assert_called_once()
    run.post(lambda: pytest.fail("post after teardown"))
    assert not loop.callbacks


def test_discovery_and_file_io_run_off_glib(loop, monkeypatch, tmp_path):
    import time
    from threading import current_thread
    from dbus_huaweisun2000_pvinverter import diagnostics

    settings, _, device = fake_device(monkeypatch, "unit.invalid")
    settings.values.update(smart_meter=2, modbus_unit=1)
    main_thread = current_thread()
    seen = []

    def identity(**kwargs):
        seen.append(current_thread())
        return dict(
            Model="M3",
            ModelID=1,
            SN="fake",
            PN="a",
            FirmwareVersion="1",
            SoftwareVersion="1",
            HardwareVersion="1",
        )

    device.getStaticData.side_effect = identity

    def load(*args, **kwargs):
        seen.append(current_thread())
        return None

    monkeypatch.setattr(m.pv_diagnostics, "configured", load)
    monkeypatch.setattr(diagnostics, "STATE_FILE", tmp_path / "meter.json")

    def pump():
        time.sleep(0.001)
        loop.callbacks.pop(max(loop.callbacks))()

    loop.main.run.side_effect = pump

    def start(**kwargs):
        assert current_thread() is main_thread
        assert kwargs["energy"] is not None
        settings.request_restart()
        return driver

    driver = Mock()
    monkeypatch.setattr(m, "DbusSun2000Service", start)
    m.main()
    driver.diagnostics.reader.close.assert_called_once()
    assert len(seen) == 2 and seen[0] is seen[1] and main_thread not in seen
    assert not loop.callbacks
    device.invSun2000.disconnect.assert_called_once()


@pytest.mark.parametrize("stage", ["zone", "history"])
def test_stop_between_startup_stages_never_registers_pv(loop, monkeypatch, stage):
    settings, _, device = fake_device(monkeypatch, "lab.invalid")
    serve = Mock()
    monkeypatch.setattr(m, "DbusSun2000Service", serve)
    with m.lifecycle.Lifecycle() as run:
        if stage == "zone":
            settings.request_timezone = Future
        worker = Mock()
        worker.submit.return_value = Future()
        loop.main.run.side_effect = loop.signals[signal.SIGTERM]
        m._serve(settings, device, {"SN": "lab"}, worker, run, Mock())
        assert run.stopping
    serve.assert_not_called()
    assert worker.submit.call_count == int(stage == "history")
    assert not loop.callbacks


@pytest.mark.parametrize(
    "identity", [None, dict(Model="M3", SN="unknown"), dict(SN="abc", Model="")]
)
def test_unavailable_device_honors_total_startup_deadline(loop, monkeypatch, identity):
    settings, _, device = fake_device(monkeypatch, "lab.invalid")
    device.getStaticData.return_value = identity
    now = [100]
    monkeypatch.setattr(
        m, "_serve", lambda *args: pytest.fail("published incomplete identity")
    )
    monkeypatch.setattr(m.lifecycle, "monotonic", lambda: now[0])

    def immediate(worker, action):
        result = Future()
        result.set_result(action())
        return result

    monkeypatch.setattr(m.bootstrap.DeviceWorker, "submit", immediate)

    def advance():
        now[0] += 10
        loop.callbacks.pop(max(loop.callbacks))()

    loop.main.run.side_effect = advance
    with pytest.raises(SystemExit) as error:
        m.main()
    assert error.value.code == 1
    assert now[0] == 220
    assert device.getStaticData.call_count == 12
    device.invSun2000.disconnect.assert_called_once()
    assert not loop.callbacks


def test_stop_while_discovery_waits_for_retry(loop, monkeypatch):
    settings, _, device = fake_device(monkeypatch, "lab.invalid")

    def immediate(action):
        pending = Future()
        pending.set_result(None)
        return pending

    worker = Mock()
    worker.__enter__ = Mock(return_value=worker)
    worker.__exit__ = Mock(return_value=False)
    worker.submit.side_effect = immediate
    monkeypatch.setattr(m.bootstrap, "DeviceWorker", lambda close: worker)
    loop.main.run.side_effect = lambda: loop.signals[signal.SIGINT]()
    m.main()
    worker.submit.assert_called_once()
    assert not loop.callbacks


def test_guarded_restart_rejects_swapped_unit_before_history_or_service(
    loop, monkeypatch, tmp_path
):
    from dbus_huaweisun2000_pvinverter import recovery
    from dbus_huaweisun2000_pvinverter.poll_watchdog import ModbusStall
    from dbus_huaweisun2000_pvinverter.device_identity import DeviceIdentity

    path = tmp_path / "guard"
    monkeypatch.setattr(recovery, "STATE", path)
    settings, _, device = fake_device(monkeypatch, "lab.invalid")
    settings.values.update(modbus_port=502, modbus_unit=7)
    now = 100
    monkeypatch.setattr(recovery, "monotonic", lambda: now)
    visits = []

    def inspect(*args):
        visits.append((now, device.identity.rating))
        if len(visits) == 1:
            device.identity.check_rating(30000, True)
            raise ModbusStall("meter")
        device.power_sample_valid = True

    def immediate(worker, action):
        f = Future()
        f.set_result(action())
        return f

    monkeypatch.setattr(m, "_serve", inspect)
    monkeypatch.setattr(m.bootstrap.DeviceWorker, "submit", immediate)

    def start(serial):
        device.identity = DeviceIdentity(("lab.invalid", 502, 7), serial, "M3", "v1")
        device.getStaticData.return_value = dict(SN=serial, Model="M3")
        m.main()

    def wake():
        nonlocal now
        now += 5
        loop.callbacks.pop(max(loop.callbacks))()

    loop.main.run.side_effect = wake
    with pytest.raises(SystemExit):
        start("A01")
    assert path.is_file()
    assert device.invSun2000.disconnect.call_count == 1
    with pytest.raises(SystemExit):
        start("B02")
    assert visits == [(100, None)]
    assert path.is_file()
    start("A01")
    assert visits == [(100, None), (135, 30000)]
    assert not path.exists()
    assert not loop.callbacks


def test_recovery_does_not_connect_to_changed_endpoint(loop, monkeypatch, tmp_path):
    from dbus_huaweisun2000_pvinverter import recovery
    from dbus_huaweisun2000_pvinverter.device_identity import DeviceIdentity

    monkeypatch.setattr(recovery, "STATE", tmp_path / "guard")
    settings, factory, device = fake_device(monkeypatch, "new.invalid")
    factory.side_effect = AssertionError("Unexpected connection")
    settings.values.update(modbus_port=502, modbus_unit=7)
    now = 1
    monkeypatch.setattr(recovery, "monotonic", lambda: now)
    recovery.arm(DeviceIdentity(("original.invalid", 502, 7), "A01", "M3", "v1"), None)

    def wake():
        nonlocal now
        now += 5
        loop.callbacks.pop(max(loop.callbacks))()

    loop.main.run.side_effect = wake
    with pytest.raises(SystemExit):
        m.main()
    factory.assert_not_called()
    device.getStaticData.assert_not_called()
    assert recovery.STATE.exists()


def test_heartbeat_is_owned_by_glib_and_parent_loss_stops_driver(loop, monkeypatch):
    import os

    read, write = os.pipe()
    monkeypatch.setenv("HUAWEI_WATCHDOG_FD", str(write))
    with os.fdopen(write, "wb"), m.lifecycle.Lifecycle() as run:
        with os.fdopen(read, "rb"):
            os.set_blocking(read, False)
            assert run.managed
            pulse = loop.callbacks[max(loop.callbacks)]
            assert pulse()
            assert os.read(read, 1) == b"."
        assert not pulse()
        assert run.stopping


def test_process_guard_persists_before_serve_and_survives_crash(
    loop, monkeypatch, tmp_path
):
    import os
    from dbus_huaweisun2000_pvinverter.device_identity import DeviceIdentity

    monkeypatch.setattr(m.recovery, "STATE", tmp_path / "guard")
    settings, _, device = fake_device(monkeypatch, "lab.invalid")
    device.identity = DeviceIdentity(("lab.invalid", 502, 7), "A01", "M3", "v1")
    device.getStaticData.return_value = dict(SN="A01", Model="M3")

    def immediate(worker, action):
        f = Future()
        f.set_result(action())
        return f

    monkeypatch.setattr(m.bootstrap.DeviceWorker, "submit", immediate)

    def fail(*args):
        assert m.recovery._load().expected == device.identity
        raise RuntimeError("GLib failed")

    monkeypatch.setattr(m, "_serve", fail)
    read, write = os.pipe()
    monkeypatch.setenv("HUAWEI_WATCHDOG_FD", str(write))
    with os.fdopen(write, "wb"), os.fdopen(read, "rb"), pytest.raises(SystemExit):
        m.main()
    assert m.recovery._load().expected == device.identity
