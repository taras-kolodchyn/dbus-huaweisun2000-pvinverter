"""Bounded shutdown, worker ownership and startup without GX hardware."""

from concurrent.futures import Future
from threading import Event, current_thread, enumerate as threads
from unittest.mock import Mock

import pytest

from dbus_huaweisun2000_pvinverter.device_worker import DeviceWorker
from driver_lab.venus import service as m


def test_blocked_read_does_not_delay_shutdown_or_lose_socket_ownership(caplog):
    entered, release, closed = Event(), Event(), Event()
    events = []

    def read():
        entered.set()
        assert release.wait(3)
        events.append(("read", current_thread()))
        return 123

    def disconnect():
        events.append(("closed", current_thread()))
        closed.set()

    worker = DeviceWorker(disconnect)
    try:
        pending = worker.submit(read)
        assert entered.wait(2)
        assert not worker.close(timeout=0)
        assert not closed.is_set()
        with pytest.raises(RuntimeError):
            worker.submit(read)
    finally:
        release.set()
        assert worker.close(timeout=2)
    assert pending.result() == 123
    assert events == [("read", events[0][1]), ("closed", events[0][1])]
    assert events[0][1] is not current_thread()
    assert "still busy" in caplog.text


def test_worker_recovers_after_operation_failure_and_disconnect_error(caplog):
    with DeviceWorker(Mock(side_effect=OSError("offline"))) as worker:
        with pytest.raises(TimeoutError):
            worker.submit(Mock(side_effect=TimeoutError())).result(2)
        assert worker.submit(lambda: 42).result(2) == 42
    assert "offline" in caplog.text


def test_thousand_start_stop_cycles_leave_no_worker_alive():
    before = set(threads())
    disconnect = Mock()
    for _ in range(1000):
        with DeviceWorker(disconnect) as worker:
            assert worker.submit(current_thread).result(2) is not current_thread()
    assert disconnect.call_count == 1000
    assert not [t for t in threads() if t not in before and t.name == "modbus"]


def test_startup_wait_yields_to_glib_and_rejects_timeout(monkeypatch):
    monkeypatch.setattr(m.lifecycle.GLib, "MainLoop", Mock(), raising=False)
    run = m.lifecycle.Lifecycle()
    pending = Future()
    now = [10]
    monkeypatch.setattr(m.lifecycle, "monotonic", lambda: now[0])

    def tick(ms):
        assert ms == 50
        now[0] += 1

    monkeypatch.setattr(run, "run", tick)
    with pytest.raises(TimeoutError, match="discovery"):
        run.wait_for(pending, "discovery", timeout=2)
    assert now[0] == 12 and not pending.done()
    pending.set_result(33)
    assert run.wait_for(pending, "discovery") == 33
    run.request_stop()
    assert run.wait_for(pending, "discovery") is None


def test_pending_request_can_be_cancelled_before_it_starts():
    release = Event()
    entered = Event()

    def block():
        entered.set()
        release.wait(2)

    with DeviceWorker(Mock()) as worker:
        busy = worker.submit(block)
        assert entered.wait(2)
        pending = worker.submit(lambda: pytest.fail("cancelled task ran"))
        assert pending.cancel()
        with pytest.raises(RuntimeError):
            worker.submit(lambda: None)
        release.set()
        busy.result(2)
    assert pending.cancelled()


def test_shutdown_cancels_queued_work_without_interrupting_active_read():
    started, release = Event(), Event()
    next_read = Mock()

    def block():
        started.set()
        return release.wait(3)

    with DeviceWorker(Mock()) as worker:
        active = worker.submit(block)
        assert started.wait(2)
        try:
            queued = worker.submit(next_read)
            assert not worker.close(timeout=0)
            assert queued.cancelled()
            assert not active.done()
        finally:
            release.set()
    assert active.result(1)
    next_read.assert_not_called()
