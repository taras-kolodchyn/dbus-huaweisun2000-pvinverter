"""Adapter between private ESS D-Bus ticks and a serialized synthetic dongle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ess_dongle import TimedDongle, MAX_SAMPLE_AGE
from ess_ownership import Ownership
from simulate_dbus_power_limit import DIAG, LIMIT, PHASE_POWERS, RATING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any
    from simulation_types import Row

INVENTORY_MS = 2000


class TimedModel:
    """Keep independent grid metering alive even during a Huawei outage."""

    last_stamp: int | None
    pv: Row | None
    queued: tuple[int, float] | None
    previous_grid: float | None
    paths: Row

    def __init__(self, session: TimedDongle) -> None:
        if not isinstance(session, TimedDongle):
            raise ValueError("Expected the lab's synthetic Smart Dongle")
        self.session = session
        self.ownership = Ownership(RATING, 3)
        self.second = -1
        self.queued = self.last_stamp = self.pv = self.previous_grid = None
        transport = "timed-loopback" if session.device.loopback else "timed-memory"
        self.paths = {
            LIMIT: None,
            DIAG + "State": "waiting",
            DIAG + "RequestWatts": None,
            DIAG + "Transport": transport,
            DIAG + "SampleAgeMs": None,
        }

    def request(self, watts: float, *, sender: str | None = None) -> bool:
        if not self.ownership.authorize(sender) or not self.session.accepts(watts):
            return False
        # SetValue is delivered on GLib between simulated seconds. No write
        # is backdated into a second that the controller has already seen.
        if self.queued is None or watts < self.queued[1]:
            self.queued = (self.session.epoch, watts)
        return True

    def step(self, *, sample_site: Callable[..., Any]) -> None:
        lab = self.session
        self.second += 1
        if self.ownership.reason:
            lab.stop(self.ownership.reason)
        # Two seconds for the initial inventory on the fixed-delay fixture.
        lab.advance(INVENTORY_MS + 1000 * self.second, defer_dispatch=True)
        flow = sample_site(self.second, lab.physical_w, 12000)
        if flow is not None:
            grid = sum(flow.grid)
            if self.previous_grid is not None and self.previous_grid - grid >= 3000:
                lab.load_drop()
            self.previous_grid = grid
        request = None
        if self.queued is not None:
            epoch, watts = self.queued
            self.queued = None
            if epoch == lab.epoch and lab.request(watts):
                request = watts
        lab.advance(lab.now)
        stamp = lab.sample_at
        age = lab.now - stamp if stamp is not None else None
        if age is None or age > MAX_SAMPLE_AGE or lab.power is None:
            stamp = None
        self.new_sample = self.second == 0 or self.last_stamp != stamp
        self.last_stamp = stamp
        assert stamp is None or lab.power is not None
        self.pv = (
            None
            if stamp is None or lab.power is None
            else {
                "/Ac/Power": lab.power,
                "/Ac/MaxPower": RATING,
                "/Ac/NumberOfPhases": 3,
                "/Diagnostics/DeviceStatus": 512,
                "/StatusCode": 7,
                **dict.fromkeys(PHASE_POWERS, lab.power / 3),
            }
        )
        self.paths[LIMIT] = lab.observed
        self.paths[DIAG + "State"] = lab.state
        self.paths[DIAG + "RequestWatts"] = request
        self.paths[DIAG + "SampleAgeMs"] = age
