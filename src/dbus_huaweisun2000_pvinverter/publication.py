"""Commit PV data and its diagnostics in a single Venus D-Bus batch."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from . import pv_diagnostics
from .polling import PollState
from .telemetry import Row as Sample

if TYPE_CHECKING:
    from vedbus import VeDbusService

LOG = logging.getLogger(__name__)


class PVPublisher:
    def __init__(self, bus: VeDbusService, name: str, state: PollState) -> None:
        self.bus = bus
        self.name = name
        self.state = state

    @staticmethod
    def _write_diagnostics(paths: VeDbusService, state: PollState) -> None:
        for path, value in state.diagnostics().items():
            paths[path] = value

    def publish(self, sample: Sample, latency: float) -> PollState:
        pending = self.state.success(sample, time.time(), latency)
        with self.bus as paths:
            for path, value in sample.items():
                if path in paths:
                    paths[path] = value
            paths["/Latency"] = latency
            paths["/Connected"] = 1
            if "/Ac/StatusCode" in paths:
                paths["/Ac/StatusCode"] = sample.get("/StatusCode")
            message = sample.get("status_message")
            if message or ("/Status" in paths and paths["/Status"]):
                paths["/Status"] = message or ""
            self._write_diagnostics(paths, pending)
        return pending

    def failed(self, error: Exception) -> PollState:
        failed = self.state.failure()
        LOG.warning(
            "Update failed for %s (failure #%d, retry in %.1fs): %s",
            self.name,
            failed.consecutive,
            failed.delay_ms / 1000,
            error,
        )
        try:
            self.publish_offline(failed, str(error))
        except Exception:
            # A broken D-Bus connection must not swallow the next poll.
            LOG.exception("Could not publish offline status")
        return failed

    def publish_offline(self, state: PollState, reason: str) -> None:
        """Retry an interrupted offline batch without counting another failure."""
        with self.bus as paths:
            paths["/Connected"] = 0
            paths["/StatusCode"] = None
            paths["/Diagnostics/DeviceStatus"] = None
            if "/Ac/StatusCode" in paths:
                paths["/Ac/StatusCode"] = None
            for path in (
                "/Ac/Power",
                "/Dc/Power",
                "/Yield/Power",
                "/Ac/L1/Power",
                "/Ac/L2/Power",
                "/Ac/L3/Power",
            ):
                if path in paths:
                    paths[path] = None
            paths["/Status"] = f"Update failed: {reason}"[:80]
            self._write_diagnostics(paths, state)

    def health(
        self, monitor: pv_diagnostics.Monitor, sample: pv_diagnostics.Sample | None
    ) -> None:
        try:
            row = monitor.update(sample, time.time())
            with self.bus as paths:
                for key, value in row.items():
                    path = pv_diagnostics.ROOT + key
                    if paths[path] != value:
                        paths[path] = value
        except Exception:
            LOG.exception("Could not refresh inverter health diagnostics")
