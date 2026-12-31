"""Independent, timestamped lab measurements for synthetic source recovery."""

from dataclasses import dataclass
import math

# Model tolerances only, in watts. No site settings or I/O.
AGREEMENT_W = 50


def valid(value):
    return type(value) in (float, int) and math.isfinite(value)


@dataclass(frozen=True)
class Evidence:
    meter_tick: int
    phase_ticks: tuple
    phases: tuple
    meter_w: float
    pv_estimate_w: float
    bms_tick: int
    charge_w: float
    load_cap_w: int
    mppt_used: float = 0
    mppt_reserve: float = 0

    def issue(self, now, power, rating, *, grid):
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
        if grid:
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
