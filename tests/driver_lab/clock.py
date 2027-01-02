"""Virtual scheduling shared by the fault matrix and long runs."""

from concurrent.futures import Future
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from unittest.mock import patch

from dbus_huaweisun2000_pvinverter import (
    power_readiness,
    publication,
    shadow_coordinator,
    smart_meter,
)
from .venus import poll_cycle, service


@dataclass
class VirtualClock:
    now: float = 100.0

    def monotonic(self):
        return self.now

    def time(self):
        return 1700000000 + self.now

    @contextmanager
    def install(self):
        # Keep pytest, Hypothesis and wall-clock measurements on real time.
        with ExitStack() as stack:
            for module in (
                power_readiness,
                publication,
                shadow_coordinator,
                smart_meter,
                poll_cycle,
                service,
            ):
                stack.enter_context(patch.object(module, "time", self))
            yield self


class VirtualWorker:
    """Model completions queued on GLib. No background I/O or sleep."""

    def __init__(self):
        self.work = []
        self.callbacks = []
        self.peak = 0

    def submit(self, action):
        future = Future()
        self.work.append((action, future))
        self.peak = max(self.peak, len(self.work))
        if self.peak > 1:
            raise AssertionError("overlapping worker operations")
        return future

    def idle_add(self, callback, value):
        self.callbacks.append((callback, value))

    def respond(self):
        action, future = self.work.pop(0)
        try:
            result = action()
        except Exception as exc:
            future.set_exception(exc)
        else:
            future.set_result(result)
        callback, value = self.callbacks.pop(0)
        callback(value)
        return lambda: callback(value)

    def drain(self):
        while self.work:
            self.respond()

    def install(self):
        return patch.object(service.GLib, "idle_add", self.idle_add, create=True)
