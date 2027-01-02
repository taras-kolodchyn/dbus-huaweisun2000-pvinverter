"""One bounded, coalescing writer for meter and PV health snapshots."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
from threading import Condition, Thread
import time
from types import TracebackType
from typing import Self

from .history import write_snapshot

LOG = logging.getLogger(__name__)


def retry_delay(attempt: int) -> int:
    return min(300, 5 * 2 ** min(attempt - 1, 6))


@dataclass
class _Pending:
    raw: bytes
    since: float
    due: float
    failures: int = 0


@dataclass(frozen=True)
class Status:
    state: str
    pending: int
    failures: int
    coalesced: int
    recovered: int
    oldest_seconds: float
    write_ms: float


class HistoryWriter:
    """Protect queue metadata only. Disk I/O and logging never hold the lock."""

    def __init__(
        self,
        *,
        write: Callable[[Path, bytes], None] = write_snapshot,
        retry: float | None = None,
    ):
        self._write = write
        self._retry = retry
        self._changed = Condition()
        self._pending: dict[Path, _Pending] = {}
        self._stopping = False
        self._lost = False
        self._failures = self._coalesced = self._recoveries = 0
        self._write_ms = 0.0
        self._thread = Thread(target=self._run, name="history", daemon=True)
        self._thread.start()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if not self.close():
            LOG.error("Stopped with unsaved monitoring history")

    def submit(self, path: Path, raw: bytes) -> None:
        with self._changed:
            if self._stopping:
                raise RuntimeError("history writer stopped")
            if path in self._pending:
                self._coalesced += 1
                self._pending[path].raw = raw
            else:
                if len(self._pending) >= 2:
                    raise ValueError("only meter and health history may be queued")
                now = time.monotonic()
                self._pending[path] = _Pending(raw, now, now)
            self._changed.notify_all()

    def recovered(self) -> None:
        with self._changed:
            self._recoveries += 1

    def status(self) -> Status:
        with self._changed:
            now = time.monotonic()
            items = self._pending.values()
            age = max((now - p.since for p in items), default=0.0)
            state = "saving" if items else "idle"
            if any(p.failures for p in items):
                state = "retrying"
            elif age >= 1:
                state = "slow"
            return Status(
                state,
                len(items),
                self._failures,
                self._coalesced,
                self._recoveries,
                round(age, 3),
                self._write_ms,
            )

    def flush(self, timeout: float) -> bool:
        with self._changed:
            return (
                self._changed.wait_for(lambda: not self._pending, timeout)
                and not self._lost
            )

    def close(self, timeout: float = 2) -> bool:
        with self._changed:
            self._stopping = True
            self._changed.notify_all()
        self._thread.join(timeout)
        return not self._thread.is_alive() and not self._lost

    def _next(self) -> tuple[Path, bytes] | None:
        with self._changed:
            while self._pending or not self._stopping:
                if not self._pending:
                    self._changed.wait()
                    continue
                path, job = min(self._pending.items(), key=lambda pair: pair[1].due)
                remaining = job.due - time.monotonic()
                if self._stopping or remaining <= 0:
                    return path, job.raw
                self._changed.wait(remaining)
            return None

    def _run(self) -> None:
        while request := self._next():
            path, raw = request
            start = time.monotonic()
            try:
                self._write(path, raw)
            except OSError as error:
                LOG.warning("Cannot persist %s: %s", path.name, error)
                self._complete(path, raw, start, False)
            else:
                self._complete(path, raw, start, True)

    def _complete(self, path: Path, raw: bytes, start: float, success: bool) -> None:
        with self._changed:
            now = time.monotonic()
            self._write_ms = round((now - start) * 1000, 2)
            job = self._pending.pop(path)
            if not success:
                self._failures += 1
                job.failures += 1
                if self._stopping:
                    self._lost = True
                else:
                    delay = (
                        retry_delay(job.failures)
                        if self._retry is None
                        else self._retry
                    )
                    job.due = now + delay
                    self._pending[path] = job
            elif job.raw != raw:
                # A newer immutable snapshot arrived during the write.
                self._pending[path] = _Pending(job.raw, now, now)
            self._changed.notify_all()
