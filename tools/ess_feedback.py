"""Grid-only sensitivity study. No I/O, device access or hardware defaults."""

from collections import deque
from dataclasses import dataclass

HOLDS = (3, 5, 10, 15, 30)
MAX_REQUEST_GAP = 6  # Stock fixture normally calls SetValue every five seconds.


@dataclass(frozen=True)
class Feedback:
    """Synchronous synthetic site sample. Grid import and battery charge are +."""

    second: int
    position: int
    mode: int
    pv: float
    available: float  # Known only to the synthetic plant.
    grid: tuple
    battery: float
    setpoint: int
    grid_connected: bool
    phase_control: bool

    def valid(self, now, rating):
        def finite(w):
            return type(w) in (float, int) and -rating <= w <= rating

        return (
            type(self.second) is int
            and self.second >= 0
            and self.second == now
            and type(self.position) is int
            and self.position in (1, 2)
            and type(self.mode) is int
            and self.mode in (1, 2)
            and self.grid_connected is True
            and self.phase_control is True
            and finite(self.available)
            and finite(self.pv)
            and 0 <= self.pv <= self.available
            and finite(self.battery)
            and finite(self.setpoint)
            and self.setpoint >= 0
            and isinstance(self.grid, tuple)
            and len(self.grid) == 3
            and all(map(finite, self.grid))
        )


def delay_for(watts):
    """Experimental thresholds for sustained discharge under curtailment."""
    for threshold, delay in ((2000, 3), (1000, 5), (500, 10), (200, 15)):
        if watts >= threshold:
            return delay
    return 30


class ResponseGuard:
    """Only filter actual ESS requests. The existing planner owns the lease."""

    def __init__(self, rating):
        self.rating = rating
        self.history = deque(maxlen=max(HOLDS) + 1)
        self.last_tick = self.context = None
        self.reset()
        self.status = {}

    def reset(self):
        self.history.clear()
        self.last_request = self.floor = None

    def filter(self, now, request, limit, readback, power, sample, waiting):
        """A reduction wins even if a previous AC response is still in flight."""
        info = self.status = dict(
            response="missing",
            discharge_w=0,
            hold_s=None,
            during_ramp=False,
            action="idle",
        )
        valid = (
            isinstance(sample, Feedback)
            and sample.valid(now, self.rating)
            and type(power) in (int, float)
            and power == sample.pv
        )
        context = (
            (sample.position, sample.mode, sample.setpoint, limit) if valid else None
        )
        if self.last_tick != now - 1 or self.context != context:
            self.reset()
        self.context, self.last_tick = context, now
        room = 0
        if waiting or readback != limit:
            info["response"] = "unconfirmed"
        elif valid:
            if power > limit:
                info["response"] = "above-limit"
            elif power == sample.available and power < limit:
                info["response"] = "available"
            elif power < limit:
                info["response"] = "below-limit"
            else:
                info["response"] = "settled"
                spare = max(0, sample.available - limit)
                # Coincidence, not a claim that all discharge could be avoided.
                info["discharge_w"] = min(spare, max(0, -sample.battery))
                grid = sum(sample.grid) if sample.mode == 1 else 3 * min(sample.grid)
                room = int(min(spare, grid - sample.setpoint, self.rating * 0.02))
        info["during_ramp"] = request is not None and info["response"] in (
            "above-limit",
            "below-limit",
            "unconfirmed",
        )
        if request is not None and request <= limit:
            self.reset()
            info["action"] = "tighten" if request < limit else "equal"
            return request
        if room <= 0:
            self.reset()
            info["action"] = "no-margin" if info["response"] == "settled" else "wait"
            return None if request is None else limit
        if self.last_request is not None and now - self.last_request > MAX_REQUEST_GAP:
            self.reset()
        if request is not None:
            self.last_request = now
            self.floor = request if self.floor is None else min(self.floor, request)
        if self.floor is None:
            return None
        required = delay_for(info["discharge_w"])
        self.history.append((required, room))
        info.update(hold_s=required, action="hold")
        if request is None:
            return None
        for seconds in HOLDS:
            if len(self.history) <= seconds:
                continue
            window = list(self.history)[-seconds - 1 :]
            if all(delay <= seconds for delay, _ in window):
                allowed = min(self.floor, limit + min(w for _, w in window))
                info.update(hold_s=seconds, action="raise")
                self.reset()
                # A bounded step can leave part of this request outstanding.
                # Require fresh measurements for the new limit and another
                # ESS request before releasing any of that remainder.
                if allowed < request:
                    self.context = (*context[:3], allowed)
                    self.last_request = now
                    self.floor = request
                return allowed
        return limit
