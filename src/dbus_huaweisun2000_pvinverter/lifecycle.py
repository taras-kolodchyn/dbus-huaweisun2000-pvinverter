"""Own GLib sources for one service lifetime, including discovery and stop."""

from __future__ import annotations

from collections.abc import Callable
import signal
from threading import Lock
from types import TracebackType
from typing import Self

from gi.repository import GLib


class Lifecycle:
    """Leave GLib before draining the reader. Release its queued replies last."""

    def __init__(self) -> None:
        self.loop = GLib.MainLoop()
        self.stopping = False
        self._error: Exception | None = None
        self._sources: set[int] = set()
        self._lock = Lock()

    def __enter__(self) -> Self:
        try:
            for signum in (signal.SIGTERM, signal.SIGINT):
                self._sources.add(GLib.unix_signal_add(0, signum, self._stop))
        except Exception:
            self._clear()
            raise
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._clear()

    def _clear(self) -> None:
        for source in self._sources:
            GLib.source_remove(source)
        self._sources.clear()

    def _stop(self) -> bool:
        self.stopping = True
        self.loop.quit()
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
            source = register(dispatch)
            self._sources.add(source)
        return source

    def timer(self, ms: int, action: Callable[[], bool]) -> int:
        return self._schedule(lambda cb: GLib.timeout_add(ms, cb), action)

    def post(self, action: Callable[[], None]) -> None:
        self._schedule(GLib.idle_add, action)

    def run(self, timeout_ms: int | None = None) -> None:
        if timeout_ms is not None:
            self.timer(timeout_ms, self._wake)
        self.loop.run()
        if self._error is not None:
            raise self._error

    def _wake(self) -> bool:
        self.loop.quit()
        return False
