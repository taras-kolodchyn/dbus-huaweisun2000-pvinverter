"""Offline response of a balanced three-phase PV inverter to recorded GX targets."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ess_inverter import SimulatedInverter
from ess_planner import Supervisor

if TYPE_CHECKING:
    from collections.abc import Sequence
    from ess_watchdog import Plan
    from simulation_types import Row, ShadowSample


@dataclass(frozen=True)
class Dynamics:
    gradients: tuple[float, ...] = (0.5, 1, 2, 5)
    response_delay: float = 2
    readback_delay: int = 1
    deadband_w: int = 100

    def __post_init__(self) -> None:
        if (
            not self.gradients
            or len(set(self.gradients)) != len(self.gradients)
            or any(
                type(g) not in (float, int) or not 0 < g <= 100 for g in self.gradients
            )
        ):
            raise ValueError("Expected distinct gradients in (0, 100] percent/s")
        if (
            type(self.response_delay) not in (int, float)
            or not 0 <= self.response_delay <= 60
        ):
            raise ValueError("Response delay must be 0..60 seconds")
        if type(self.readback_delay) is not int or not 1 <= self.readback_delay <= 60:
            raise ValueError("Readback delay must be 1..60 seconds")
        if type(self.deadband_w) is not int or not 1 <= self.deadband_w <= 10000:
            raise ValueError("Rise deadband must be 1..10000 W")


class RiseGuard:
    """Suppress small rebounds, but release a sustained plateau after 60 s."""

    limit: int | None
    since: int | None
    floor: int | None

    def __init__(self, band: int) -> None:
        self.band = band
        self.floor = self.since = self.limit = None

    def filter(self, tick: int, target: int, limit: int, power: float) -> int:
        # A reduction always enters the existing planner unchanged. Its normal
        # confirmation, timeout and minimum-change policies still apply.
        if self.limit != limit:
            self.since = self.floor = None
            self.limit = limit
        if target <= limit:
            self.since = self.floor = None
            return target
        if power > limit or target - limit < self.band:
            if self.since is None:
                self.since = tick
                self.floor = target
            assert self.floor is not None
            self.floor = min(target, self.floor)
            if power > limit or tick - self.since < 60:
                return limit
            return self.floor
        self.since = self.floor = None
        return target


class GridRun:
    """One policy and slope. Reset the model at every break in grid coverage."""

    counts: Counter[str]
    energy: dict[str, float]
    covered: float
    unconfirmed: float
    context: Sequence[int] | None
    last: float
    pair_stamp: float | None
    target: int | None
    output: float | None
    queue: deque[tuple[float, int]]
    cap: float
    state: str | None
    peak: float
    phase_peak: float

    def __init__(
        self, config: Dynamics, gradient: float, guarded: bool, ttl: int
    ) -> None:
        self.config = config
        self.gradient = gradient
        self.guarded = guarded
        self.ttl = ttl
        self.counts = Counter()
        self.energy = defaultdict(int)
        self.peak = self.phase_peak = self.covered = self.unconfirmed = 0
        self.context = None

    def start(self, now: float, context: Sequence[int]) -> None:
        self.context = context
        rating = context[-1]
        self.controller = Supervisor("trace", rating, rating, 3, self.ttl)
        self.pv = SimulatedInverter(
            rating,
            rating,
            rating,
            self.gradient,
            device_ttl=self.ttl,
            readback_delay=self.config.readback_delay,
            response_delay=self.config.response_delay,
        )
        self.guard = RiseGuard(self.config.deadband_w)
        self.origin = self.last = now
        self.tick = -1
        self.pair_stamp = self.target = None
        self.direction = self.output_direction = 0
        self.output = None
        self.queue = deque()
        self.cap = self.goal = rating
        self.counts["segments"] += 1

    def ramp(self, duration: float) -> None:
        # Only commanded clipping slews. An irradiance drop can always reduce
        # output immediately. A tighter cap starts at the available power,
        # without waiting for a 30 kW setpoint to descend to e.g. 12 kW.
        step = self.pv.ramp * duration
        if self.goal < self.cap:
            self.cap = max(self.goal, min(self.cap, self.available) - step)
        else:
            self.cap = min(self.goal, self.cap + step)

    def advance(self, end: int) -> None:
        # A newer command must not restart the delay of an earlier command.
        start: float = self.tick
        while self.queue and self.queue[0][0] <= end:
            due, goal = self.queue.popleft()
            self.ramp(due - start)
            self.goal = goal
            start = due
        self.ramp(end - start)

    def decide(self, second: int, request: int | None, visible: int) -> Plan:
        return self.controller.tick(second, request, visible)

    def plan(self, second: int, request: int | None) -> None:
        before = self.pv.limit
        visible = self.pv.observe(second)
        if self.pv.limit != before:
            self.queue.clear()
            self.goal = self.pv.limit
            self.counts["expiries"] += 1
        if self.guarded and request is not None:
            filtered = self.guard.filter(
                second, request, self.pv.limit, min(self.cap, self.available)
            )
            if filtered < request:
                self.counts["guarded_requests"] += 1
            request = filtered
        plan = self.decide(second, request, visible)
        self.state = plan.state
        cmd = plan.command_watts
        previous = self.pv.limit
        self.pv.dispatch(second, cmd)
        if cmd is not None:
            self.counts["commands"] += 1
            if cmd == previous:
                self.counts["renewals"] += 1
            else:
                direction = 1 if cmd > previous else -1
                if self.direction and self.direction != direction:
                    self.counts["reversals"] += 1
                self.direction = direction
                self.counts["changes"] += 1
                self.queue.append((self.pv.ramp_start, cmd))
        self.tick = second

    def integrate(self, duration: float) -> None:
        power = min(self.available, self.cap)
        if self.output is not None and abs(power - self.output) >= 1:
            direction = 1 if power > self.output else -1
            if self.output_direction and direction != self.output_direction:
                self.counts["output_reversals"] += 1
            self.output_direction = direction
        self.output = power
        lost = self.available - power
        grid = self.grid + lost
        phases = [x + lost / 3 for x in self.phases]
        for i, w in enumerate(phases, 1):
            self.energy[f"l{i}_export"] += max(0, -w) * duration
        self.covered += duration
        if self.state == "unconfirmed":
            self.unconfirmed += duration
        self.peak = max(self.peak, -grid)
        self.phase_peak = max(self.phase_peak, -min(phases))
        for key, watts in (
            ("available", self.available),
            ("curtailed", lost),
            ("net_export", max(0, -grid)),
            ("net_import", max(0, grid)),
            ("additional_import", max(0, grid) - max(0, self.grid)),
            ("phase_export", sum(max(0, -w) for w in phases)),
        ):
            self.energy[key] += watts * duration

    def step(
        self, now: float, sample: ShadowSample | None, row: Row, shed: int
    ) -> None:
        if row["State"] != "grid":
            self.context = None
            return
        assert sample is not None
        stamp, pv, pair, _, gx, position = sample
        context = (position, gx["ActiveInput"], int(pv["/Ac/MaxPower"]))
        if self.context != context or not row["IntervalSeconds"]:
            self.start(now, context)
        end = round(now - self.origin)
        # Map the one-second controller clock onto the actual recorded interval.
        # For skipped ticks keep the preceding pair until the new one arrives.
        if self.tick >= 0:
            dt = (now - self.last) / max(1, end - self.tick)
            if end == self.tick:
                self.integrate(dt)
            while self.tick < end:
                self.integrate(dt)
                self.advance(self.tick + 1)
                if self.tick + 1 == end:
                    break
                self.plan(self.tick + 1, None)
        self.last = now
        self.available = pair["Generation"]
        self.grid = pair["GridPower"] - shed
        self.phases = tuple(pair[f"L{i}/GridPower"] - shed / 3 for i in (1, 2, 3))
        if end > self.tick:
            fresh = stamp != self.pair_stamp or row["Target"] != self.target
            self.plan(end, row["Target"] if fresh else None)
            self.pair_stamp, self.target = stamp, row["Target"]

    def report(self) -> Row:
        return dict(
            gradient_pct_s=self.gradient,
            policy="guarded" if self.guarded else "baseline",
            covered_s=round(self.covered, 3),
            unconfirmed_s=round(self.unconfirmed, 3),
            peak_net_export_w=round(self.peak, 2) if self.covered else None,
            peak_phase_export_w=round(self.phase_peak, 2) if self.covered else None,
            **{
                k: self.counts[k]
                for k in (
                    "segments",
                    "commands",
                    "renewals",
                    "changes",
                    "reversals",
                    "output_reversals",
                    "guarded_requests",
                    "expiries",
                )
            },
            **{
                key + "_wh": round(self.energy[key] / 3600, 4) if self.covered else None
                for key in (
                    "available",
                    "curtailed",
                    "net_export",
                    "net_import",
                    "additional_import",
                    "phase_export",
                )
            },
        )
