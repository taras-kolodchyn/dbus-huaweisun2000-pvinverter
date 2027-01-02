"""Serialize one PV → meter → readiness cycle, even during worker retries."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import logging
import time
from typing import TYPE_CHECKING

from gi.repository import GLib

from . import power_readiness, pv_diagnostics
from .publication import PVPublisher
from .smart_meter import SmartMeterMonitor
from .telemetry import Row

if TYPE_CHECKING:
    from .connector_modbus import ModbusDataCollector2000Delux

LOG = logging.getLogger(__name__)
Result = Callable[[], Row | None]


@dataclass(frozen=True)
class PVObservation:
    """Associate validity and the original monotonic start with this PV sample."""

    start: float
    values: Row | None
    measured: bool

    def probe_rating(self) -> float | None:
        if (
            self.measured
            and self.values
            and self.values.get("/Diagnostics/DeviceStatus") in (512, 513)
        ):
            return self.values.get("/Ac/MaxPower")
        return None


class PollCoordinator:
    """Only Modbus operations may run on the worker. Complete on the GLib thread."""

    def __init__(
        self,
        connector: ModbusDataCollector2000Delux,
        publisher: PVPublisher,
        *,
        executor: ThreadPoolExecutor | None,
        meter: SmartMeterMonitor | None,
        probe: power_readiness.PowerProbe | None,
        monitor: pv_diagnostics.Monitor | None,
        schedule: Callable[[int], None],
        on_pv: Callable[[object], None],
        on_meter: Callable[[PVObservation, Row | None, bool], None],
        on_probe: Callable[[Row | None], None],
    ) -> None:
        self.connector = connector
        self.publisher = publisher
        self.executor = executor
        self.meter = meter
        self.probe = probe
        self.monitor = monitor
        self.schedule = schedule
        self.on_pv = on_pv
        self.on_meter = on_meter
        self.on_probe = on_probe
        self._busy = False

    def _read(self, operation: Result, complete: Callable[[Result], None]) -> None:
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
        future.add_done_callback(lambda done: GLib.idle_add(complete, done.result))

    def update(self) -> bool:
        if not self._busy:
            self._busy = True
            self._read(
                self.connector.getData, partial(self._finish_pv, time.monotonic())
            )
        return False

    def _finish_pv(self, start: float, result: Result) -> None:
        previous = self.publisher.state
        try:
            sample = result()
            if sample is None:
                raise RuntimeError("Modbus returned no data")
            latency = round((time.monotonic() - start) * 1000, 1)
            state = self.publisher.publish(sample, latency)
        except Exception as error:
            # Neither a failed read nor a failed D-Bus flush qualifies the sample.
            sample = None
            state = self.publisher.failed(error)
        else:
            if previous.consecutive:
                LOG.info(
                    "Recovered %s after %d failed update(s)",
                    self.publisher.name,
                    previous.consecutive,
                )
            LOG.debug("Updated %s in %.1fms", self.publisher.name, latency)

        self.publisher.state = state
        if self.monitor is not None:
            self.publisher.health(
                self.monitor,
                self.connector.diagnostic_sample if sample is not None else None,
            )
        if state.mode != previous.mode:
            LOG.info(
                "Polling mode for %s changed to %s (%dms)",
                self.publisher.name,
                state.mode,
                state.delay_ms,
            )
        self.on_pv(sample.get("/Ac/MaxPower") if sample else None)
        observation = PVObservation(
            start,
            sample,
            sample is not None and getattr(self.connector, "power_sample_valid", True),
        )
        self._diagnostics(observation, state.delay_ms)

    def _diagnostics(self, pv: PVObservation, delay_ms: int) -> None:
        # Preserve the synchronous meter-only cadence. With a worker or probe
        # the next timeout is armed only after the final read leaves the socket.
        due = None
        if self.probe is None and (self.executor is None or self.meter is None):
            self.schedule(delay_ms)
        else:
            due = time.monotonic() + delay_ms / 1000
        if self.meter is not None:
            self._read(
                partial(self.meter.poll, inverter_connected=pv.values is not None),
                partial(self._finish_meter, pv, due),
            )
        else:
            self._after_meter(pv, due)

    def _finish_meter(
        self, pv: PVObservation, due: float | None, result: Result
    ) -> None:
        try:
            self.on_meter(pv, result(), True)
        except Exception:
            LOG.exception("Could not update Smart Meter diagnostics")
            self.on_meter(pv, {"State": "read-error"}, False)
        finally:
            self._after_meter(pv, due)

    def _after_meter(self, pv: PVObservation, due: float | None) -> None:
        if self.probe is not None:
            self._read(
                partial(self.probe.poll, pv.probe_rating()),
                partial(self._finish_probe, due),
            )
        else:
            self._complete(due)

    def _finish_probe(self, due: float | None, result: Result) -> None:
        try:
            row = result()
            if row is not None:
                self.on_probe(row)
        except Exception:
            LOG.exception("Could not update power readiness diagnostics")
            self.on_probe(None)
        finally:
            self._complete(due)

    def _complete(self, due: float | None) -> None:
        self._busy = False
        if due is not None:
            self.schedule(round((due - time.monotonic()) * 1000))
