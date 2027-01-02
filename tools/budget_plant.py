"""Synthetic loads, inverter ramp and energy scores for write-budget replays."""

from collections import deque
from dataclasses import dataclass, field
from typing import Any

from simulate_shadow_stability import site
from write_budget import RATING

DISCHARGE_LIMIT = 16000
GRID_TARGET = 50


def conditions(scenario: str, t: int) -> tuple[int, int]:
    if scenario == "mixed-pulses":
        phase = t % 180
        on = 20 <= phase < 55 or 75 <= phase < 160
        return 8000, 3050 + 1200 * on
    if scenario == "staircase":
        return 14000, (
            (9000, 6000, 3000, 0)[min(t % 120 // 5, 3)] if t % 120 < 30 else 12000
        )
    if scenario == "cloudy-pump":
        sun, loads, _ = site("heat-pump", t)
        if t % 1800 < 600:
            sun = 3600
    else:
        sun, loads, _ = site(scenario, t)
    return sun, sum(loads)


@dataclass
class _Plant:
    """Electrical state and cumulative scores survive a controller restart."""

    output: int
    cap: int = RATING
    previous_demand: int = 0
    peak_export: int = 0
    zero_peak: int = 0
    zero_export: int = 0
    drop_peak: int = 0
    export: int = 0
    discharge: int = 0
    writes: int = 0
    hour_peak: int = 0
    late: int = 0
    last: int | None = None
    recent: deque[int] = field(default_factory=deque)

    def apply(self, tick: int, target: int | None, request: int | None) -> None:
        if target is not None:
            self.last = tick
            self.cap = target
            self.writes += 1
            while self.recent and self.recent[0] <= tick - 3600:
                self.recent.popleft()
            self.recent.append(tick)
            self.hour_peak = max(self.hour_peak, len(self.recent))
        if request is not None and self.cap > request:
            self.late += 1

    def respond(self, available: int, demand: int, rate: int) -> int:
        # One-second ramp. Cloud loss can reduce PV instantly.
        self.output = min(
            available,
            max(self.output - rate, min(self.output + rate, self.cap, available)),
        )
        surplus = max(0, self.output - demand)
        self.export += surplus
        self.peak_export = max(self.peak_export, surplus)
        if demand == 0:
            self.zero_peak = max(self.zero_peak, self.output)
            self.zero_export += self.output
        if demand < self.previous_demand:
            self.drop_peak = max(self.drop_peak, surplus)
        self.previous_demand = demand
        self.discharge += min(
            DISCHARGE_LIMIT, max(0, demand - GRID_TARGET - self.output)
        )
        return surplus

    def scores(self) -> dict[str, Any]:
        return dict(
            writes=self.writes,
            hour_peak=self.hour_peak,
            peak_export_w=self.peak_export,
            zero_load_peak_w=self.zero_peak,
            zero_load_export_ws=self.zero_export,
            load_drop_peak_w=self.drop_peak,
            export_ws=self.export,
            discharge_ws=self.discharge,
            export_wh=round(self.export / 3600, 3),
            discharge_wh=round(self.discharge / 3600, 3),
            cap_above_request_count=self.late,
        )
