"""Serialize one PV → meter → readiness cycle, even during worker retries."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import logging
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

from gi.repository import GLib

from . import power_readiness, pv_diagnostics
from .publication import PVPublisher
from .power_shadow import MAX_AGE
from .samples import Fields, MonotonicSeconds, is_power
from .smart_meter import SmartMeterMonitor
from .telemetry import Row

if TYPE_CHECKING:
    from .connector_modbus import ModbusDataCollector2000Delux

LOG = logging.getLogger(__name__)
Result = Callable[[], Row | None]


@dataclass(frozen=True)
class PVObservation:
    """Associate validity and the original monotonic start with this PV sample."""

    start: MonotonicSeconds
    values: Fields | None
    measured: bool

    def probe_rating(self) -> float | None:
        if (
            self.measured
            and self.values
            and self.values.get("/Diagnostics/DeviceStatus") in (512, 513)
        ):
            rating = self.values.get("/Ac/MaxPower")
            return rating if is_power(rating) else None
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
        on_expire: Callable[[bool], None],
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
        self.on_expire = on_expire
        self._started: float | None = None
        self._pv_start: float | None = None
        self._meter_start: float | None = None
        self._discard = False
        self._pending_expiry: bool | None = None
        self._ticket: object | None = None
        self._reported = False

    @staticmethod
    def _expired(start: float | None, now: float) -> bool:
        return start is not None and not 0 <= now - start <= MAX_AGE

    def watchdog(self) -> bool:
        """Run on GLib independently of the single Modbus worker."""
        now = time.monotonic()
        if self._expired(self._started, now):
            self._discard = True
        # Long configured intervals expire a pair, not the connection.
        overdue = self.publisher.state.interval_ms < MAX_AGE * 1000 and self._expired(
            self._pv_start, now
        )
        if (overdue or self._discard) and not self._reported:
            self._reported = True
            self._pv_start = self._meter_start = None
            self.publisher.state = self.publisher.state.failure()
            self._pending_expiry = True
            LOG.warning("PV poll expired for %s", self.publisher.name)
        elif self._expired(self._meter_start, now):
            self._meter_start = None
            self._pending_expiry = False
        self._flush_expiry()
        return True

    def _flush_expiry(self) -> None:
        lost = self._pending_expiry
        if lost is None:
            return
        try:
            try:
                if lost:
                    self.publisher.publish_offline(
                        self.publisher.state, "PV poll expired"
                    )
                    if self.monitor is not None:
                        self.publisher.health(self.monitor, None)
                    self.on_pv(None)
            finally:
                self.on_expire(lost)
        except Exception:
            LOG.exception("Retrying expired diagnostics on next tick")
        else:
            self._pending_expiry = None

    def _deliver(
        self, ticket: object, complete: Callable[[Result], None], result: Result
    ) -> None:
        if ticket is not self._ticket:
            return
        self._ticket = None
        # A queued reply may beat the next timer tick. Never touch the
        # worker-owned caches before the operation has returned.
        self.watchdog()
        if self._discard:
            self.connector.discard_sample()
            if self.probe is not None:
                self.probe.reset()
            if self.meter is not None:
                self.meter.reset()
            self._complete(None)
            self.schedule(self.publisher.state.delay_ms)
            return
        complete(result)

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
        self._ticket = object()
        deliver = partial(self._deliver, self._ticket, complete)
        future.add_done_callback(lambda done: GLib.idle_add(deliver, done.result))

    def update(self) -> bool:
        if self._started is None:
            self._started = time.monotonic()
            self._read(self.connector.getData, partial(self._finish_pv, self._started))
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

        self._pv_start = start if sample is not None else None
        if sample is not None:
            self._pending_expiry = None
            self._reported = False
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
            MonotonicSeconds(start),
            MappingProxyType(sample.copy()) if sample is not None else None,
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
            row = result()
            if row is not None:
                online = row.get("State") in ("online", "partial")
                self._meter_start = pv.start if online else None
            self.on_meter(pv, row, True)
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
        self._started = None
        self._discard = self._reported = False
        if due is not None:
            self.schedule(round((due - time.monotonic()) * 1000))
