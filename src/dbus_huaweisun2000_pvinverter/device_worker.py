"""Single owner of the device connection, including its final disconnect."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
import logging
from threading import Condition, Thread
from types import TracebackType
from typing import Protocol, Self, TypeVar

LOG = logging.getLogger(__name__)
T = TypeVar("T")


class Reader(Protocol):
    def submit(self, operation: Callable[[], T], /) -> Future[T]: ...


class DeviceWorker:
    """One producer on GLib, one consumer. Never steal a busy worker's socket.

    A blocked library call cannot be cancelled safely. A daemon lets the service
    supervisor replace this process after the grace period. Unlike a Python
    executor it has no implicit, unbounded interpreter shutdown join.
    """

    def __init__(self, disconnect: Callable[[], None]) -> None:
        self._disconnect = disconnect
        self._condition = Condition()
        self._work: tuple[Callable[[], None], Callable[[], bool]] | None = None
        self._closing = False
        self._thread = Thread(target=self._run, name="modbus", daemon=True)
        self._thread.start()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def submit(self, operation: Callable[[], T], /) -> Future[T]:
        future: Future[T] = Future()

        def invoke() -> None:
            if future.set_running_or_notify_cancel():
                try:
                    value = operation()
                except Exception as error:
                    future.set_exception(error)
                else:
                    future.set_result(value)

        with self._condition:
            if self._closing or self._work is not None:
                raise RuntimeError("Reader stopped or request already queued")
            self._work = invoke, future.cancel
            self._condition.notify()
        return future

    def _run(self) -> None:
        try:
            while True:
                with self._condition:
                    self._condition.wait_for(
                        lambda: self._closing or self._work is not None
                    )
                    if self._work is None:
                        return
                    action, _ = self._work
                    self._work = None
                action()
        finally:
            try:
                self._disconnect()
            except Exception:
                LOG.exception("Modbus disconnect failed")

    def close(self, timeout: float = 5) -> bool:
        with self._condition:
            self._closing = True
            queued, self._work = self._work, None
            self._condition.notify()
        # Cancellation can invoke callbacks. Never call them under the lock.
        if queued is not None:
            _, cancel = queued
            cancel()
        self._thread.join(timeout)
        if self._thread.is_alive():
            LOG.error(
                "Reader still busy after %.2fs, leaving socket with owner", timeout
            )
            return False
        return True
