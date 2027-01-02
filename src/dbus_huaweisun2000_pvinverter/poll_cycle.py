"""Serialize one PV → meter → readiness cycle, even during worker retries."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
import logging
import time
from types import MappingProxyType
from typing import TYPE_CHECKING

from gi.repository import GLib

from . import power_readiness, pv_diagnostics
from .publication import PVPublisher
from .read_dispatch import ReadDispatcher, Result, PendingRead
from .poll_watchdog import Expiry, ModbusStall, Phase, PollWatchdog
from .samples import Fields, MonotonicSeconds, is_power, measured_generation
from .smart_meter import SmartMeterMonitor
from .telemetry import Row

if TYPE_CHECKING:
    from .device_worker import Reader
    from .connector_modbus import ModbusDataCollector2000Delux

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class PVObservation:
    """An absent row means offline. An empty row marks a rejected PV frame."""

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


@dataclass(frozen=True)
class Invalidation:
    """Keep the original failed read time across D-Bus publication retries."""

    event: Expiry
    reason: str = ""
    failed_pv: PVObservation | None = None


class PollCoordinator:
    """Only Modbus operations may run on the worker. Complete on the GLib thread."""

    def __init__(
        self,
        connector: ModbusDataCollector2000Delux,
        publisher: PVPublisher,
        *,
        executor: Reader | None,
        meter: SmartMeterMonitor | None,
        probe: power_readiness.PowerProbe | None,
        monitor: pv_diagnostics.Monitor | None,
        schedule: Callable[[int], None],
        on_pv: Callable[[PVObservation | None], None],
        on_meter: Callable[[PVObservation, Row | None, bool], None],
        on_probe: Callable[[Row | None], None],
        on_expire: Callable[[Invalidation], None],
        post: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self.connector = connector
        self.publisher = publisher
        self.reads = ReadDispatcher(
            executor,
            self._deliver,
            post,
            lambda deliver, task: GLib.idle_add(deliver, task),
        )
        self.meter = meter
        self.probe = probe
        self.monitor = monitor
        self.schedule = schedule
        self.on_pv = on_pv
        self.on_meter = on_meter
        self.on_probe = on_probe
        self.on_expire = on_expire
        self._watch = PollWatchdog()
        self._pending: Invalidation | None = None
        self.recovered = 0
        self.last_recovery = ""

    def watchdog(self) -> bool:
        """Run on GLib independently of the single Modbus worker."""
        pending = self.reads.pending
        if pending is not None and pending.future.done():
            self.recovered += 1
            self.last_recovery = pending.stage
            self._deliver(pending)
        else:
            self._check_expiry()
            if (
                pending is not None
                and self._watch.stalled(time.monotonic())
                and not pending.future.done()
            ):
                # The worker still owns the socket. Fence its queued completion
                # before unwinding Lifecycle, even if it returns during shutdown.
                self.reads.pending = None
                raise ModbusStall(f"Modbus worker stalled during {pending.stage}")
        return True

    def _check_expiry(self) -> None:
        now = time.monotonic()
        event = self._watch.check(now, self.publisher.state.interval_ms)
        if event in (Expiry.PV, Expiry.CYCLE):
            self._fail(event, "PV poll expired")
        elif event is Expiry.PAIR:
            self._pending = Invalidation(event)
        self._flush_expiry()

    def _fail(
        self, event: Expiry, reason: str, failed_pv: PVObservation | None = None
    ) -> None:
        first = self._watch.failed(event)
        self.publisher.state = self.publisher.state.failure(counted=not first)
        if first:
            LOG.warning(
                "Update failed for %s (failure #%d, retry in %.1fs): %s",
                self.publisher.name,
                self.publisher.state.consecutive,
                self.publisher.state.delay_ms / 1000,
                reason,
            )
        self._pending = Invalidation(event, reason, failed_pv)

    def _flush_expiry(self) -> None:
        notice = self._pending
        if notice is None:
            return
        try:
            try:
                if notice.event is not Expiry.PAIR:
                    self.publisher.publish_offline(self.publisher.state, notice.reason)
                    if self.monitor is not None:
                        self.publisher.health(self.monitor, None)
                    self.on_pv(None)
            finally:
                self.on_expire(notice)
        except Exception:
            LOG.exception("Retrying offline diagnostics on next tick")
        else:
            self._pending = None

    def _reset_readers(self) -> None:
        # Only called when no worker owns these caches.
        if self.probe is not None:
            self.probe.reset()
        if self.meter is not None:
            self.meter.reset()

    def _retry(self) -> None:
        self._reset_readers()
        self._complete(None)
        self.schedule(self.publisher.state.delay_ms)

    def _deliver(self, pending: PendingRead) -> None:
        # Only GLib can claim a completion. A delayed idle callback may arrive
        # after the watchdog has consumed it and started another read.
        if pending is not self.reads.pending:
            return
        self.reads.pending = None
        self._check_expiry()
        if self._watch.phase is Phase.DRAINING:
            self.connector.discard_sample()
            self._retry()
            return
        pending.complete(pending.future.result)

    def update(self) -> bool:
        start = time.monotonic()
        if self._watch.begin(start):
            self.reads.submit(
                "pv", self.connector.getData, partial(self._finish_pv, start)
            )
        return False

    def _finish_pv(self, start: float, result: Result) -> None:
        previous = self.publisher.state
        try:
            sample = result()
            if sample is None:
                raise RuntimeError("Modbus returned no data")
            if getattr(self.connector, "session_restored", False):
                # No stale meter, partial probe or held decision may cross sockets.
                self._reset_readers()
                self.on_expire(Invalidation(Expiry.CYCLE))
            latency = round((time.monotonic() - start) * 1000, 1)
            valid = measured_generation(sample) is not None
            state = (
                self.publisher.publish(sample, latency)
                if valid
                else self.publisher.publish_invalid(sample)
            )
        except Exception as error:
            # Neither a failed read nor a failed D-Bus flush qualifies the sample.
            self._fail(
                Expiry.READ_FAILED,
                str(error),
                PVObservation(MonotonicSeconds(start), None, False),
            )
            self._flush_expiry()
            self._retry()
            return
        else:
            if previous.consecutive:
                LOG.info(
                    "Recovered %s after %d failed update(s)",
                    self.publisher.name,
                    previous.consecutive,
                )
            LOG.debug("Updated %s in %.1fms", self.publisher.name, latency)

        self._watch.pv_start = start
        if self._pending is not None and self._pending.event is not Expiry.PAIR:
            self._pending = None
        self.publisher.state = state
        if self.monitor is not None:
            self.publisher.health(
                self.monitor,
                self.connector.diagnostic_sample,
            )
        if state.mode != previous.mode:
            LOG.info(
                "Polling mode for %s changed to %s (%dms)",
                self.publisher.name,
                state.mode,
                state.delay_ms,
            )
        observation = PVObservation(
            MonotonicSeconds(start),
            MappingProxyType(sample.copy() if valid else {}),
            valid and getattr(self.connector, "power_sample_valid", True),
        )
        self.on_pv(observation)
        self._diagnostics(observation, state.delay_ms)

    def _diagnostics(self, pv: PVObservation, delay_ms: int) -> None:
        # Preserve the synchronous meter-only cadence. With a worker or probe
        # the next timeout is armed only after the final read leaves the socket.
        due = None
        if self.probe is None and (self.reads.executor is None or self.meter is None):
            self.schedule(delay_ms)
        else:
            due = time.monotonic() + delay_ms / 1000
        if self.meter is not None:
            self.reads.submit(
                "meter",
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
                self._watch.meter_start = pv.start if online else None
            self.on_meter(pv, row, True)
            if row is not None:
                self._pending = None
        except Exception:
            LOG.exception("Could not update Smart Meter diagnostics")
            self.on_meter(pv, {"State": "read-error"}, False)
        finally:
            self._after_meter(pv, due)

    def _after_meter(self, pv: PVObservation, due: float | None) -> None:
        if self.probe is not None and pv.values:
            self.reads.submit(
                "probe",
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
        self._watch.finish()
        if due is not None:
            self.schedule(round((due - time.monotonic()) * 1000))
