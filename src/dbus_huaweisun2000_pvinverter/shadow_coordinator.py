"""Match existing PV, meter and GX samples without opening a connection."""

from __future__ import annotations

from collections.abc import Callable
import logging
import time
from typing import TYPE_CHECKING

from . import gx_events, power_shadow, victron_shadow
from .telemetry import Row as Sample
from .victron_reader import VictronReader

if TYPE_CHECKING:
    from vedbus import VeDbusService
    from .poll_cycle import PVObservation

LOG = logging.getLogger(__name__)


class ShadowCoordinator:
    """Own estimate history and keep wall time stable across reuse of a GX sample."""

    def __init__(
        self,
        bus: VeDbusService,
        reader: VictronReader | None,
        position: Callable[[], int | None],
        on_gx: Callable[[Sample], None],
    ) -> None:
        self._dbusservice = bus
        self.reader = reader
        self.position = position
        self.on_gx = on_gx
        self.model = power_shadow.PowerShadow()
        self.victron = victron_shadow.VictronShadow()
        self._gx_wall_sample: float | None = None
        self._gx_wall_time = 0.0
        self._published_signals: frozenset[str] | None = None

    def _estimate(
        self,
        observation: PVObservation,
        snapshot: Sample | None,
    ) -> tuple[str | None, Sample | None]:
        # Bound skew from the beginning of the PV read, including retries.
        now = time.time()
        pv = observation.values
        pv_time = now - (time.monotonic() - observation.start)
        problem: str | None
        result: Sample | None
        if pv is None:
            problem = "inverter-offline"
            result = self.model.reset(problem)
        elif not observation.measured:
            problem = "invalid-power"
            result = self.model.reset(problem)
        else:
            problem = power_shadow.pv_problem(pv, pv_time, now)
            result = self.model.update(pv, pv_time, snapshot, now)
        return problem, result

    def observe(self, observation: PVObservation, snapshot: Sample | None) -> None:
        problem: str | None = "error"
        result = None
        try:
            problem, result = self._estimate(observation, snapshot)
            if result is not None:
                self._publish_shadow(result)
        except Exception:
            problem = "error"
            LOG.exception("Could not update shadow estimates")
            try:
                self._publish_shadow(self.model.reset("error"))
            except Exception:
                LOG.exception("Could not clear shadow diagnostics")
        try:
            self.victron.observe(observation.start, observation.values, problem, result)
        except Exception:
            LOG.exception("Could not match Victron shadow sample")
            self.victron = victron_shadow.VictronShadow()
        self.refresh()

    def expire(self, pv_lost: bool, failed_pv: PVObservation | None = None) -> None:
        # Clear holds even if publishing fails. Only a new pair can restore them.
        if failed_pv is not None:
            problem, row = self._estimate(failed_pv, None)
            self.victron.observe(failed_pv.start, None, problem, row)
            assert row is not None
        else:
            row = self.model.reset("stale")
            row["PairIssue"] = "pv-expired" if pv_lost else "pair-expired"
            self.victron.expire(pv_lost)
        try:
            self._publish_shadow(row)
        finally:
            self.refresh()

    def poll(self) -> bool:
        if self.reader is None:
            return False
        self.refresh()
        try:
            self.reader.poll(self.refresh)
        except Exception:
            LOG.exception("Could not read Victron shadow inputs")
            self.reader.snapshot = None
            self.refresh()
        return True

    def refresh(self) -> None:
        active: frozenset[str] = frozenset()
        try:
            if self.reader is not None:
                active = self.reader.signals
            complete = active == gx_events.SIGNALS
            sample = self.reader.snapshot if self.reader and complete else None
            now = time.monotonic()
            data = self.victron.evaluate(now, sample, self.position())
            if self.reader and not complete and data["State"] == "gx-unavailable":
                data["Reason"] = "signal-coverage"
            if sample and 0 <= now - sample[0] <= victron_shadow.GX_MAX_AGE:
                # Repeated evaluations of one GX poll must use one timestamp.
                if self._gx_wall_sample != sample[0]:
                    self._gx_wall_time = time.time() - (now - sample[0])
                    self._gx_wall_sample = sample[0]
                data["GxTimestamp"] = self._gx_wall_time
                data["LastUpdateTimestamp"] = int(self._gx_wall_time)
        except Exception:
            LOG.exception("Could not calculate Victron shadow diagnostics")
            self.victron = victron_shadow.VictronShadow()
            data = victron_shadow.empty("error")
        self._publish_gx(data, active)

    def _publish_gx(self, data: Sample, active: frozenset[str]) -> None:
        try:
            with self._dbusservice as service:
                for key, value in data.items():
                    service[victron_shadow.ROOT + key] = value
                if active != self._published_signals:
                    for key, status in gx_events.diagnostics(active).items():
                        service[gx_events.ROOT + key] = status
            self._published_signals = active
        except Exception:
            self._published_signals = None
            LOG.exception("Could not publish Victron shadow diagnostics")
            data = victron_shadow.empty("error")
        self.on_gx(data)

    def _publish_shadow(self, result: Sample) -> None:
        with self._dbusservice as s:
            for name, value in result.items():
                s[power_shadow.ROOT + name] = value
