"""Own GLib sources for one service lifetime, including discovery and stop."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
import os
import signal
from time import monotonic
from threading import Lock
from types import TracebackType
from typing import Self, TypeVar

from gi.repository import GLib

from .process_watchdog import CHANNEL

T = TypeVar("T")


class Lifecycle:
    """Leave GLib before draining the reader. Release its queued replies last."""

    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        self.managed = CHANNEL in os.environ
        self.stopping = False
        self._startup_deadline = float("inf")
        self._error: Exception | None = None
        self._sources: set[int] = set()
        self._lock = Lock()

    def __enter__(self) -> Self:
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                self._sources.add(GLib.unix_signal_add(0, signum, self._stop))
            if self.managed:
                fd = int(os.environ[CHANNEL])
                os.set_blocking(fd, False)
                self.timer(1000, lambda: self._pulse(fd))
        except Exception:
            self._clear()
            raise
        return self

    def _pulse(self, fd: int) -> bool:
        try:
            os.write(fd, b".")
            return True
        except OSError:
            self._error = ConnectionError("Watchdog heartbeat pipe lost")
            self.request_stop()
            return False

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._clear()

    def _clear(self) -> None:
        with self._lock:
            self.stopping = True
        for source in self._sources:
            GLib.source_remove(source)
        self._sources.clear()

    def request_stop(self) -> None:
        if not self.stopping:
            self.stopping = True
            self.loop.quit()

    def _stop(self) -> bool:
        self.request_stop()
        return True  # Keep the signal source until cleanup.

    def _schedule(
        self,
        register: Callable[[Callable[[], bool]], int],
        action: Callable[[], bool | None],
    ) -> int:
        def dispatch() -> bool:
            try:
                if not self.stopping and action() is True:
                    return True
            except Exception as error:
                # GLib otherwise logs a Python exception and drops the timer.
                self._error = error
                self._stop()
            with self._lock:
                self._sources.remove(source)
            return False

        # An idle reply can be dispatched while the background thread registers it.
        with self._lock:
            if self.stopping:
                return 0
            source = register(dispatch)
            self._sources.add(source)
        return source

    def timer(self, ms: int, action: Callable[[], bool]) -> int:
        return self._schedule(lambda cb: GLib.timeout_add(ms, cb), action)

    def post(self, action: Callable[[], None]) -> None:
        self._schedule(GLib.idle_add, action)

    def run(self, timeout_ms: int | None = None) -> None:
        if self.stopping:
            return
        if timeout_ms is not None:
            self.timer(timeout_ms, self._wake)
        self.loop.run()
        if self._error is not None:
            raise self._error

    def begin_startup(self) -> None:
        # Waiting for the user to configure a host is outside this window.
        self._startup_deadline = monotonic() + 120

    def startup_remaining(self) -> float:
        remaining = self._startup_deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("Startup exceeded 120s")
        return remaining

    def wait_for(self, pending: Future[T], label: str, timeout: float = 60) -> T | None:
        """Pump GLib during startup. A timed-out attempt never shares a new socket."""
        deadline = min(self._startup_deadline, monotonic() + timeout)
        while not self.stopping:
            if monotonic() >= deadline:
                raise TimeoutError(f"{label} exceeded {timeout}s")
            if pending.done():
                return pending.result()
            self.run(50)
        return None

    def _wake(self) -> bool:
        self.loop.quit()
        return False
