"""Optional supervised launcher. Only the child imports GLib and opens Modbus."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import logging
from math import isfinite
import os
from pathlib import Path
from select import select
import signal
import subprocess
import sys
from threading import Event
from time import monotonic

from . import history

CHANNEL = "HUAWEI_WATCHDOG_FD"
NAME = "dbus-huaweisun2000-pvinverter-watchdog"
LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Policy:
    first: float = 120
    interval: float = 30
    grace: float = 10
    warn_kib: int = 128 * 1024


@contextmanager
def lease(root: Path) -> Iterator[int]:
    # Inherited across exec so even a killed launcher cannot admit a second
    # driver while the original child still has the transport open.
    with (root / (NAME + ".lock")).open("ab") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield handle.fileno()


def _recent(root: Path, now: float) -> list[float]:
    try:
        row = history.read_snapshot(root / (NAME + ".json"), require_checksum=True)
    except FileNotFoundError:
        return []
    stamps = row["failures"]
    if not isinstance(stamps, list) or len(stamps) > 3:
        raise ValueError("Invalid failure budget")
    if any(
        type(t) not in (int, float) or not isfinite(t) or not 0 <= t <= now
        for t in stamps
    ):
        raise ValueError("Invalid failure time")
    return sorted(t for t in stamps if t + 3600 > now)


def remaining(root: Path, now: float) -> float:
    failures = _recent(root, now)
    if not failures:
        return 0
    if len(failures) == 3:
        return failures[0] + 3600 - now
    return max(0.0, failures[-1] + (5 if len(failures) == 1 else 30) - now)


def _save(root: Path, failures: list[float]) -> None:
    history.replace_file(
        root / (NAME + ".json"), history.encode(dict(version=1, failures=failures))
    )


def rss_kib(pid: int, proc: Path = Path("/proc")) -> int | None:
    try:
        for line in (proc / str(pid) / "status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _stop(child: subprocess.Popen[bytes], grace: float) -> int:
    child.terminate()
    try:
        return int(child.wait(timeout=grace) != 0)
    except subprocess.TimeoutExpired:
        LOG.error("Driver ignored termination, waiting for forced shutdown")
        child.kill()
        child.wait()
        return 1


def watch(
    child: subprocess.Popen[bytes], pipe: int, stop: Event, policy: Policy
) -> int:
    deadline = monotonic() + policy.first
    check_memory = 0.0
    while child.poll() is None:
        if stop.is_set():
            return _stop(child, policy.grace)
        now = monotonic()
        if now >= deadline:
            LOG.error(
                "No progress on the driver main loop, terminating PID %d", child.pid
            )
            child.kill()
            child.wait()
            return 1
        if now >= check_memory:
            check_memory = now + 60
            rss = rss_kib(child.pid)
            if rss is not None and rss >= policy.warn_kib:
                LOG.warning("Driver RSS is %d KiB", rss)
        ready, _, _ = select([pipe], [], [], min(0.5, deadline - now))
        if ready:
            if os.read(pipe, 4096):
                deadline = monotonic() + policy.interval
            else:
                # EOF can precede waitpid by a few scheduler ticks.
                stop.wait(0.05)
    return int(child.returncode != 0)


def _launch(lock: int, stop: Event, command: list[str], policy: Policy) -> int:
    read, write = os.pipe()
    with os.fdopen(read, "rb"), os.fdopen(write, "wb") as writer:
        with subprocess.Popen(
            command, pass_fds=(lock, write), env={**os.environ, CHANNEL: str(write)}
        ) as child:
            writer.close()
            try:
                return watch(child, read, stop, policy)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()


def run_once(
    root: Path, stop: Event, command: list[str], policy: Policy = Policy()
) -> int:
    with lease(root) as lock:
        while not stop.is_set():
            delay = remaining(root, monotonic())
            if delay <= 0:
                break
            LOG.warning("Delaying driver launch by %.1fs", delay)
            stop.wait(delay)
        if stop.is_set():
            return 0
        now = monotonic()
        previous = _recent(root, now)
        # Persist a reservation before exec. Leave it charged on launcher death.
        _save(root, previous + [now])
        result = _launch(lock, stop, command, policy)
        _save(root, previous + ([monotonic()] if result else []))
        return result


def main(
    root: Path = Path("/run"),
    command: list[str] | None = None,
    policy: Policy = Policy(),
) -> int:
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    while not stop.is_set():
        try:
            return run_once(
                root, stop, command or [sys.executable, "-u", "-m", __package__], policy
            )
        except (
            KeyError,
            ValueError,
            TypeError,
            OSError,
            OverflowError,
            RecursionError,
        ):
            LOG.exception("Cannot start guarded driver, retrying in 60s")
            stop.wait(60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
