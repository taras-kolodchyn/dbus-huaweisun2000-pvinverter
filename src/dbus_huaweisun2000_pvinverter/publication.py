"""Commit PV data and its diagnostics in a single Venus D-Bus batch."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from . import pv_diagnostics
from .metrics import LIVE_METRICS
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

    @staticmethod
    def _write_sample(paths: VeDbusService, sample: Sample) -> None:
        # Missing keys must not silently inherit a value from the last poll.
        for path in LIVE_METRICS:
            if path in paths:
                paths[path] = sample.get(path)
        for path, value in sample.items():
            if path not in LIVE_METRICS and path in paths:
                paths[path] = value

    def publish(self, sample: Sample, latency: float) -> PollState:
        pending = self.state.success(sample, time.time(), latency)
        with self.bus as paths:
            self._write_sample(
                paths,
                {
                    **sample,
                    "/Latency": latency,
                    "/Ac/StatusCode": sample.get("/StatusCode"),
                },
            )
            paths["/Connected"] = 1
            message = sample.get("status_message")
            if message or ("/Status" in paths and paths["/Status"]):
                paths["/Status"] = message or ""
            self._write_diagnostics(paths, pending)
        return pending

    def publish_invalid(self, sample: Sample) -> PollState:
        pending = self.state.invalid_sample()
        # Device status is independent of generation and can explain a bad read.
        status = sample.get("/StatusCode")
        with self.bus as paths:
            self._write_sample(
                paths,
                {
                    "/StatusCode": status,
                    "/Ac/StatusCode": status,
                    "/Diagnostics/DeviceStatus": sample.get(
                        "/Diagnostics/DeviceStatus"
                    ),
                },
            )
            paths["/Connected"] = 1
            paths["/Status"] = (
                "Invalid PV power measurement"
                if "/Ac/Power" in sample
                else sample.get("status_message") or "Missing PV power measurement"
            )
            self._write_diagnostics(paths, pending)
        return pending

    def publish_offline(self, state: PollState, reason: str) -> None:
        """Retry an interrupted offline batch without counting another failure."""
        with self.bus as paths:
            paths["/Connected"] = 0
            self._write_sample(paths, {})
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
