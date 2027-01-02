"""Wall-clock scheduler for the isolated Venus image with one real worker."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import time
from unittest.mock import patch

from gi.repository import GLib

from .venus import service


class GLibWorker:
    monotonic = staticmethod(time.monotonic)
    now = property(lambda self: time.monotonic())

    def __init__(self):
        self.loop = GLib.MainLoop()
        self.peak = self.pending = 0
        self.error = None
        self.last_tick = self.now
        self.jitter = 0.0
        self.ticks = 0

    def heartbeat(self, tick):
        try:
            now = self.now
            self.jitter = max(self.jitter, now - self.last_tick - 1)
            self.ticks += 1
            self.last_tick = now
            return tick()
        except Exception as error:
            self.error = error
            self.loop.quit()
            return False

    @contextmanager
    def install(self, tick):
        with (
            ThreadPoolExecutor(max_workers=1) as self.pool,
            patch.object(service.GLib, "idle_add", self.idle_add, create=True),
        ):
            self.last_tick = self.now
            source = GLib.timeout_add(1000, self.heartbeat, tick)
            try:
                yield
            finally:
                if GLib.MainContext.default().find_source_by_id(source):
                    GLib.source_remove(source)

    def submit(self, action):
        if self.pending:
            raise AssertionError("overlapping worker operations")
        self.pending += 1
        self.peak = max(self.peak, self.pending)
        return self.pool.submit(action)

    def idle_add(self, callback, value):
        # GLib receives a future's result function and delivers it on its thread.
        def deliver():
            self.pending -= 1
            try:
                callback(value)
            except Exception as error:
                self.error = error
            if self.error or not self.pending:
                self.loop.quit()
            return False

        GLib.idle_add(deliver)

    def _wait(self, ms, *, deadline=False):
        def stop():
            if deadline:
                self.error = TimeoutError("worker missed the simulation deadline")
            self.loop.quit()
            return False

        source = GLib.timeout_add(ms, stop)
        try:
            self.loop.run()
        finally:
            if GLib.MainContext.default().find_source_by_id(source):
                GLib.source_remove(source)
        if self.error:
            raise self.error

    def advance(self, ms):
        self._wait(ms)

    def drain(self):
        if not self.pending:
            raise AssertionError("poll did not submit a read")
        self._wait(30000, deadline=True)
