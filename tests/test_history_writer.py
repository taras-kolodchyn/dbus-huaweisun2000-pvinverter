"""Offline persistence with deterministic stalls and local files only."""

from datetime import UTC
import errno
import json
from threading import Event, current_thread
from unittest.mock import Mock

import pytest

from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter, retry_delay
from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy, Reading
from dbus_huaweisun2000_pvinverter.pv_diagnostics import Monitor


def point(hour):
    return {
        "State": "online",
        "LastUpdateTimestamp": 1798761600 + hour * 3600,
        "Energy/Import": 120 + hour,
        "Energy/Export": 24 + hour / 4,
    }


@pytest.mark.parametrize(
    "attempt,delay", [(1, 5), (2, 10), (3, 20), (6, 160), (7, 300), (10000, 300)]
)
def test_backoff_is_bounded(attempt, delay):
    assert retry_delay(attempt) == delay


def test_meter_recovers_without_another_poll_after_disk_full(tmp_path, monkeypatch):
    path = tmp_path / "meter"
    full = Event()

    def fail_once(fd):
        if not full.is_set():
            full.set()
            raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr("os.fsync", fail_once)
    with HistoryWriter(retry=0.01) as writer:
        meter = MeterEnergy(path, zone=UTC, writer=writer)
        meter.observe(point(0))
        assert full.wait(2)
        assert writer.flush(2)
        assert writer.status().failures == 1
        assert writer.status().state == "idle"
    restored = MeterEnergy(path, zone=UTC)
    restored.observe(point(8))
    assert restored.reading() == Reading(8, 2)


def test_stalled_writer_keeps_immutable_snapshots_and_bounds_pending_work(tmp_path):
    entered, release = Event(), Event()
    calls = []

    def write(path, raw):
        calls.append((path, json.loads(raw), current_thread()))
        if len(calls) == 1:
            entered.set()
            assert release.wait(4)

    with HistoryWriter(write=write) as writer:
        meter = MeterEnergy(tmp_path / "meter", zone=UTC, writer=writer)
        health = Monitor(
            {}, source="A", path=tmp_path / "health", zone=UTC, writer=writer
        )
        try:
            meter.observe(point(0))
            assert entered.wait(2)
            for i in range(1, 101):
                meter.select(i % 6)
                health.update(None, 1798761600 + i * 301)
            status = writer.status()
            assert status.pending == 2
            assert status.coalesced >= 190
            assert not writer.flush(0)
            assert len(calls) == 1
            assert calls[0][1]["period"] == 0
            with pytest.raises(ValueError):
                writer.submit(tmp_path / "third", b"{}")
        finally:
            release.set()
        assert writer.flush(2)
        assert writer.status().pending == 0
    assert len(calls) == 3
    assert {c[2] for c in calls} == {calls[0][2]}
    assert calls[0][2] is not current_thread()
    assert [r["period"] for _, r, _ in calls if "period" in r] == [0, 4]
    with pytest.raises(RuntimeError):
        writer.submit(tmp_path / "meter", b"{}")


def test_shutdown_is_bounded_and_skips_backoff_for_final_attempt(tmp_path):
    blocked, release = Event(), Event()

    def write(path, data):
        blocked.set()
        release.wait(3)

    writer = HistoryWriter(write=write)
    try:
        writer.submit(tmp_path / "slow", b"{}")
        assert blocked.wait(2)
        assert not writer.close(timeout=0)
    finally:
        release.set()
        assert writer.close(timeout=2)
    failure = Event()

    def fail(path, data):
        failure.set()
        raise OSError(errno.EROFS, "read only")

    action = Mock(side_effect=fail)
    writer = HistoryWriter(write=action)
    writer.submit(tmp_path / "full", b"{}")
    assert failure.wait(2)
    assert not writer.close(timeout=2)
    assert action.call_count <= 2


def test_external_clock_lag_is_visible_and_storage_status_retries_without_polling(
    tmp_path, monkeypatch
):
    from driver_lab.clock import VirtualClock, VirtualWorker
    from driver_lab.monitoring import monitor
    from dbus_huaweisun2000_pvinverter import history_writer

    worker = VirtualWorker()
    busy, release = Event(), Event()

    def write(path, raw):
        busy.set()
        release.wait(3)

    with (
        VirtualClock().install() as clock,
        worker.install(),
        HistoryWriter(write=write) as writer,
    ):
        monkeypatch.setattr(history_writer, "time", clock)
        service, device, reads, timers = monitor(
            tmp_path, worker, health=False, writer=writer
        )
        paths = service._dbusservice.paths
        root = "/Diagnostics/Storage/"
        tick = timers.calls[0][1]
        assert paths[root + "State"] == "idle"
        assert all(
            not info["writeable"]
            for key, info in service._dbusservice.meta.items()
            if key.startswith(root)
        )
        try:
            writer.submit(tmp_path / "test", b"{}")
            assert busy.wait(2)
            writer.submit(tmp_path / "test", b'{"n":2}')
            clock.now += 1.25
            service._dbusservice.offline = True
            assert tick()
            service._dbusservice.offline = False
            clock.now += 1.1
            assert tick()
            assert paths[root + "Pending"] == 1
            assert paths[root + "State"] == "slow"
            assert paths[root + "WatchdogLagMs"] == 100
            assert paths[root + "OldestPendingSeconds"] == 2.35
            assert paths[root + "Coalesced"] == 1
        finally:
            release.set()
        assert writer.flush(2)
        clock.now += 1
        assert tick()
        assert paths[root + "State"] == "idle"
        assert paths[root + "Pending"] == 0
        assert not reads and not worker.work
        assert "/Ac/PowerLimit" not in paths


def test_backup_restores_health_with_consistent_identity_and_repairs_primary(tmp_path):
    path = tmp_path / "health"
    monitor = Monitor({}, source="A", path=path, zone=UTC)
    monitor.update(None, 1798761600)
    backup = tmp_path / "health.bak"
    original = backup.read_bytes()
    path.write_bytes(b'{"days":')
    with HistoryWriter() as writer:
        restored = Monitor({}, source="A", path=path, zone=UTC, writer=writer)
        assert restored.days == monitor.days and restored.days
        assert writer.status().recovered == 1
        assert writer.flush(2)
    assert path.read_bytes() == backup.read_bytes() == original
    assert not Monitor({}, source="B", path=path, zone=UTC).days


def test_shutdown_after_persistent_failure_is_logged(tmp_path, caplog):
    with HistoryWriter(
        write=Mock(side_effect=OSError(errno.ENOSPC, "disk full"))
    ) as writer:
        writer.submit(tmp_path / "test", b"{}")
    assert "unsaved monitoring history" in caplog.text


def test_retry_wait_does_not_block_another_file_or_drop_newer_state(tmp_path):
    calls = []
    ready = Event()

    def write(path, raw):
        calls.append((path.name, raw))
        if len(calls) == 1:
            raise OSError(errno.ENOSPC, "full")
        ready.set()

    with HistoryWriter(write=write) as writer:
        writer.submit(tmp_path / "meter", b"original")
        writer.submit(tmp_path / "health", b"other")
        assert ready.wait(2)
        assert not writer.flush(0.01)
        assert writer.status().state == "retrying"
        writer.submit(tmp_path / "meter", b"newer")
        assert writer.status().pending == 1
    assert calls == [("meter", b"original"), ("health", b"other"), ("meter", b"newer")]


def test_status_measures_io_duration_in_milliseconds(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from dbus_huaweisun2000_pvinverter import history_writer

    now = [100.0]

    def delayed(path, raw):
        now[0] += 0.25

    monkeypatch.setattr(
        history_writer, "time", SimpleNamespace(monotonic=lambda: now[0])
    )
    with HistoryWriter(write=delayed) as writer:
        writer.submit(tmp_path / "meter", b"{}")
        assert writer.flush(2)
        assert writer.status().write_ms == 250.0
