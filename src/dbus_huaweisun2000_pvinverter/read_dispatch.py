"""Submit one read at a time. Completion is claimed on the event loop."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import partial
import logging
from typing import TYPE_CHECKING

from .telemetry import Row

if TYPE_CHECKING:
    from .device_worker import Reader

LOG = logging.getLogger(__name__)
Result = Callable[[], Row | None]


@dataclass(frozen=True, slots=True)
class PendingRead:
    stage: str
    future: Future[Row | None]
    complete: Callable[[Result], None]


class ReadDispatcher:
    def __init__(
        self,
        executor: Reader | None,
        deliver: Callable[[PendingRead], None],
        post: Callable[[Callable[[], None]], None] | None,
        idle: Callable[[Callable[[PendingRead], None], PendingRead], object],
    ) -> None:
        self.executor = executor
        self.deliver = deliver
        self.post = post
        self.idle = idle
        self.pending: PendingRead | None = None

    def _notify(self, pending: PendingRead, done: Future[Row | None]) -> None:
        try:
            if self.post is None:
                self.idle(self.deliver, pending)
            else:
                self.post(partial(self.deliver, pending))
        except Exception:
            LOG.exception(
                "Cannot queue %s completion, awaiting watchdog", pending.stage
            )

    def submit(
        self, stage: str, operation: Result, complete: Callable[[Result], None]
    ) -> None:
        if self.executor is None:
            complete(operation)
            return
        try:
            future = self.executor.submit(operation)
        except RuntimeError as error:
            # Submission failed on the main thread. Follow the same offline,
            # backoff and invalidation path as a failed worker result.
            future = Future()
            future.set_exception(error)
            complete(future.result)
            return
        pending = self.pending = PendingRead(stage, future, complete)
        future.add_done_callback(partial(self._notify, pending))
