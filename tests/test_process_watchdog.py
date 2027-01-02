"""Exercise hung processes with real pipes, process exit and a private lock."""

from pathlib import Path
from subprocess import Popen
from threading import Event
import os
import signal
import sys
import time

import pytest


def test_stuck_child_cannot_retain_the_service_lock(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    marker = tmp_path / "blocked"
    child = f"""
import os,time
from pathlib import Path
fd=int(os.environ["{w.CHANNEL}"])
os.write(fd,b".")
Path({str(marker)!r}).touch()
time.sleep(25)
"""
    policy = w.Policy(first=4, interval=0.4)
    assert w.run_once(tmp_path, Event(), [sys.executable, "-c", child], policy) == 1
    assert marker.exists()
    assert w.remaining(tmp_path, w.monotonic()) > 0
    with w.lease(tmp_path):
        with pytest.raises(BlockingIOError), w.lease(tmp_path):
            pytest.fail("concurrent supervisor acquired the driver lock")


def test_hung_startup_and_crashing_children_spend_a_bounded_budget(
    tmp_path, monkeypatch
):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    offset = 0.0
    monkeypatch.setattr(w, "monotonic", lambda: time.monotonic() + offset)
    policy = w.Policy(first=0.15, interval=0.1)
    assert (
        w.run_once(
            tmp_path,
            Event(),
            [sys.executable, "-c", "import time; time.sleep(20)"],
            policy,
        )
        == 1
    )
    offset += 30
    assert (
        w.run_once(tmp_path, Event(), [sys.executable, "-c", "raise SystemExit(1)"])
        == 1
    )
    assert 0 < w.remaining(tmp_path, w.monotonic()) <= 30
    offset += 30
    assert (
        w.run_once(tmp_path, Event(), [sys.executable, "-c", "raise SystemExit(1)"])
        == 1
    )
    assert 3500 < w.remaining(tmp_path, w.monotonic()) <= 3600
    assert w.remaining(tmp_path, w.monotonic() + 3601) == 0


def test_healthy_heartbeat_and_normal_exit(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    child = f"""
import os, time
for i in range(10):
    os.write(int(os.environ['{w.CHANNEL}']), b'.')
    time.sleep(.05)
"""
    assert (
        w.run_once(
            tmp_path,
            Event(),
            [sys.executable, "-c", child],
            w.Policy(first=3, interval=0.3),
        )
        == 0
    )
    assert w.remaining(tmp_path, w.monotonic()) == 0


def test_shutdown_reaps_even_a_child_that_ignores_term(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    child = """
import signal, time
signal.signal(signal.SIGTERM,signal.SIG_IGN)
time.sleep(20)
"""
    stop = Event()
    with Popen([sys.executable, "-c", child]) as proc:
        try:
            time.sleep(0.2)
            stop.set()
            assert w.watch(proc, -1, stop, w.Policy(grace=0.1)) == 1
            assert proc.returncode is not None
        finally:
            proc.kill()


def test_watchdog_propagates_sigterm_without_orphan(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    code = f"""
import signal,time,os
from pathlib import Path
signal.signal(signal.SIGTERM,lambda *_: exit(0))
Path({str(tmp_path/"child")!r}).write_text(str(os.getpid()))
time.sleep(20)
"""
    parent = f"""
from dbus_huaweisun2000_pvinverter import process_watchdog as w
from pathlib import Path
import sys
raise SystemExit(w.main(Path({str(tmp_path)!r}),[sys.executable,"-c",{code!r}]))
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    with Popen([sys.executable, "-c", parent], env=env) as proc:
        try:
            deadline = time.monotonic() + 6
            while not (tmp_path / "child").exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.02)
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=5) == 0
            with pytest.raises(ProcessLookupError):
                os.kill(int((tmp_path / "child").read_text()), 0)
            assert w.remaining(tmp_path, w.monotonic()) == 0
        finally:
            proc.kill()


@pytest.mark.parametrize("values", ["bad", [False], [-1], [1, 1, 1, 1], [1e15]])
def test_bad_restart_state_denies_launch(tmp_path, values):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    w._save(tmp_path, values)
    with pytest.raises(ValueError):
        w.run_once(tmp_path, Event(), ["must-never-run"])


def test_cooldown_interruption_preserves_budget(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    w._save(tmp_path, [time.monotonic()])
    stop = Event()
    stop.wait = lambda delay: stop.set()
    assert w.run_once(tmp_path, stop, ["must-never-run"]) == 0
    assert w.remaining(tmp_path, time.monotonic()) > 0


def test_memory_pressure_is_reported_without_unnecessary_restart(
    tmp_path, monkeypatch, caplog
):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    path = tmp_path / "1" / "status"
    path.parent.mkdir()
    assert w.rss_kib(1, tmp_path) is None
    path.write_text("Name: test\nVmRSS: 141000 kB\n")
    assert w.rss_kib(1, tmp_path) == 141000
    monkeypatch.setattr(w, "rss_kib", lambda pid: 141000)
    assert (
        w.run_once(
            tmp_path, Event(), [sys.executable, "-c", "import time;time.sleep(.1)"]
        )
        == 0
    )
    assert "141000" in caplog.text


def test_failure_to_reserve_storage_does_not_spawn_driver(tmp_path, monkeypatch):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    stop = Event()
    waits = []

    def wait(delay):
        waits.append(delay)
        stop.set()

    stop.wait = wait
    monkeypatch.setattr(w, "Event", lambda: stop)
    monkeypatch.setattr(w.signal, "signal", lambda *_: None)
    marker = tmp_path / "unsafe"
    assert (
        w.main(
            tmp_path / "missing", [sys.executable, "-c", f"open({str(marker)!r},'w')"]
        )
        == 0
    )
    assert waits == [60]
    assert not marker.exists()


def test_inherited_lock_blocks_second_launcher_after_parent_loss(tmp_path):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    with w.lease(tmp_path) as lock:
        # Simulate abrupt launcher close while a child owns the inherited fd.
        child = Popen(
            [sys.executable, "-c", "import time; time.sleep(20)"], pass_fds=(lock,)
        )
    try:
        with pytest.raises(BlockingIOError):
            w.run_once(tmp_path, Event(), ["must-never-run"])
    finally:
        child.kill()
        child.wait(timeout=5)
    with w.lease(tmp_path):
        assert w.remaining(tmp_path, time.monotonic()) == 0


def test_monitor_error_reaps_child_before_unlock(tmp_path, monkeypatch):
    from dbus_huaweisun2000_pvinverter import process_watchdog as w

    children = []

    def fail(child, *args):
        children.append(child)
        raise OSError("unavailable pipe")

    monkeypatch.setattr(w, "watch", fail)
    with pytest.raises(OSError, match="unavailable pipe"):
        w.run_once(
            tmp_path, Event(), [sys.executable, "-c", "import time; time.sleep(30)"]
        )
    assert children[0].returncode is not None
    assert w.remaining(tmp_path, time.monotonic()) > 0
