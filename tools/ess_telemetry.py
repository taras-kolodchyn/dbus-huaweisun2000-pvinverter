"""Independent, timestamped lab measurements for synthetic source recovery."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Phases

# Model tolerances only, in watts. No site settings or I/O.
AGREEMENT_W = 50


def valid(value: float) -> bool:
    return type(value) in (float, int) and math.isfinite(value)


@dataclass(frozen=True)
class Evidence:
    meter_tick: int
    phase_ticks: tuple[int, ...]
    phases: Phases
    meter_w: float
    pv_estimate_w: float
    bms_tick: int
    charge_w: float
    load_cap_w: int
    mppt_used: float = 0
    mppt_reserve: float = 0

    def issue(self, now: int, power: float, rating: int, *, grid: bool) -> str | None:
        if type(self.bms_tick) is not int or self.bms_tick != now:
            return "stale-bms"
        if not valid(self.charge_w) or self.charge_w < 0:
            return "invalid-bms"
        if (
            any(
                not valid(v) or not 0 <= v <= rating
                for v in (self.mppt_used, self.mppt_reserve)
            )
            or self.mppt_reserve > self.charge_w
        ):
            return "invalid-mppt"
        if type(self.load_cap_w) is not int or not 0 <= self.load_cap_w <= rating:
            return "invalid-load"
        if not valid(self.pv_estimate_w) or not 0 <= self.pv_estimate_w <= rating:
            return "invalid-pv"
        if abs(self.pv_estimate_w - power) > AGREEMENT_W:
            return "pv-disagreement"
        return self._meter_issue(now) if grid else None

    def _meter_issue(self, now: int) -> str | None:
        if type(self.meter_tick) is not int or self.meter_tick != now:
            return "stale-meter"
        if (
            type(self.phase_ticks) is not tuple
            or len(self.phase_ticks) != 3
            or any(type(t) is not int or t != now for t in self.phase_ticks)
        ):
            return "stale-phase"
        if (
            type(self.phases) is not tuple
            or len(self.phases) != 3
            or not all(valid(w) for w in self.phases)
            or not valid(self.meter_w)
        ):
            return "invalid-meter"
        if abs(sum(self.phases) - self.meter_w) > AGREEMENT_W:
            return "meter-disagreement"
        return None


@dataclass(frozen=True)
class Balance:
    """Independent one-second VE.Bus, battery and dual DC solar observations."""

    position: int
    ve_tick: int
    battery_tick: int
    mppt_ticks: tuple[int, ...]
    active_in: Phases
    output: Phases
    battery_w: float
    mppt_w: tuple[float, ...]

    def issue(self, now: int, pv: float, evidence: Evidence) -> str | None:
        # Match the isolated Quattro model. No upstream loads or other DC
        # consumers. In position 2 the PV feeds the three inputs equally.
        from quattro_balance import ETA

        if not (
            type(self.mppt_ticks) is tuple
            and len(self.mppt_ticks) == 2
            and all(
                type(t) is int and t == now
                for t in (self.ve_tick, self.battery_tick, *self.mppt_ticks)
            )
        ):
            return "stale-balance"
        if not (
            type(self.position) is int
            and self.position in (1, 2)
            and valid(self.battery_w)
            and valid(pv)
            and pv >= 0
            and all(
                type(row) is tuple and len(row) == size and all(valid(w) for w in row)
                for row, size in (
                    (self.active_in, 3),
                    (self.output, 3),
                    (self.mppt_w, 2),
                )
            )
            and min(self.mppt_w) >= 0
        ):
            return "invalid-balance"
        expected = tuple(
            w - (pv / 3 if self.position == 2 else 0) for w in self.active_in
        )
        if any(abs(a - b) > AGREEMENT_W for a, b in zip(expected, evidence.phases)):
            return "phase-disagreement"
        if abs(sum(expected) - evidence.meter_w) > AGREEMENT_W:
            return "grid-disagreement"
        solar = sum(self.mppt_w)
        if abs(solar - evidence.mppt_used) > AGREEMENT_W:
            return "mppt-disagreement"
        # Rectifying and inverting phases incur different losses. Never net
        # their AC values before converting them to the DC side.
        expected_battery = solar
        for incoming, outgoing in zip(self.active_in, self.output):
            ac = incoming - outgoing
            expected_battery += ac * ETA if ac >= 0 else ac / ETA
        if abs(expected_battery - self.battery_w) > AGREEMENT_W:
            return "battery-disagreement"
        return None
