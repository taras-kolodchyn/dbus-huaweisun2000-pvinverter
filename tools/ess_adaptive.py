"""Opt-in AC-Out experiments. Only past, checked lab observations are used."""

from __future__ import annotations

from collections import deque
from math import ceil
from typing import TYPE_CHECKING

from ess_response import identify

if TYPE_CHECKING:
    from ess_feedback import Feedback
    from ess_telemetry import Evidence
    from simulation_types import Phases, Row


class ResponseHistory:
    """Bounded direction-specific evidence. A clipped rise cannot prove a rate."""

    rows: deque[Row]
    steps: deque[Row]
    changed: set[str]

    def __init__(self, rating: int) -> None:
        self.rating = rating
        self.reset()

    def reset(self) -> None:
        self.last = -1
        self.rows = deque(maxlen=122)
        self.steps = deque(maxlen=16)
        self.changed = set()
        self.pending = False

    def observe(self, now: int, pv: float, available: float, readback: int) -> None:
        if self.rows and (
            now != self.last + 1 or available != self.rows[-1]["available_w"]
        ):
            self.reset()
        self.last = now
        while self.steps and now - self.steps[0]["t"] > 120:
            self.steps.popleft()
        self.rows.append(
            dict(t=now, pv_w=pv, available_w=available, readback_w=readback)
        )
        if (
            not self.pending
            or len(self.rows) < 3
            or self.rows[-2]["pv_w"] != pv
            or pv != readback
        ):
            return
        steps = identify(list(self.rows), self.rating)["steps"]
        if not steps or steps[-1]["status"] == "incomplete":
            return
        self.pending = False
        step = steps[-1]
        if step["status"] != "settled":
            return
        direction = step["direction"]
        old = self.summary(direction)
        if step.get("slope_samples", 0) >= 2:
            if old["count"] and (
                abs(step["w_per_s"] - old["w_per_s"]) > old["w_per_s"] * 0.1
                or abs(step["delay_s"] - old["delay_s"]) > 1
            ):
                self.steps = deque(
                    (s for s in self.steps if s["direction"] != direction), maxlen=16
                )
                self.changed.add(direction)
            elif old["count"]:
                self.changed.discard(direction)
        self.steps.append(step)

    def sent(self, cmd: int | None, result: str) -> None:
        if cmd is None or not self.rows:
            return
        if result != "ack":
            self.reset()
            return
        if cmd != self.rows[-1]["readback_w"]:
            self.rows[-1].update(command_w=cmd, result=result)
            self.pending = True

    @property
    def lag(self) -> int:
        return max(
            (max(s["readback_s"], s.get("delay_s", 0)) for s in self.steps), default=0
        )

    def summary(self, direction: str) -> Row:
        steps = [s for s in self.steps if s["direction"] == direction]
        fits = [s for s in steps if s.get("slope_samples", 0) >= 2]
        confidence = "insufficient"
        if fits:
            confidence = "repeated" if len(fits) >= 3 else "limited"
            if direction in self.changed:
                confidence = "changed"
        return dict(
            count=len(fits),
            confidence=confidence,
            w_per_s=min((s["w_per_s"] for s in fits), default=None),
            delay_s=max((s["delay_s"] for s in fits), default=None),
            readback_s=max((s["readback_s"] for s in steps), default=None),
        )


def reserve(setpoint: int, load: float, free: float, swing: float, lag: float) -> int:
    """Synthetic PV headroom in W, independent of the actual ESS setpoint."""
    large = min(1500, load * 0.1) if load >= 5000 else 0
    uncertain = min(500, max(200, swing)) if swing >= 100 else 0
    no_room = 500 if free < 500 else 0
    delay = 150 * max(0, lag - 1)
    return max(setpoint, min(2000, ceil(max(large, no_room, 50) + uncertain + delay)))


def responsive_reserve(
    original: int,
    target: int,
    *,
    soc: float | None,
    free: float,
    absorbed: float,
    load: float,
    swing: float,
    stable: int,
    lag: float,
    rate: float,
    pump: bool,
) -> int:
    """Keep the original margin unless a small load has been steady."""
    if (
        (type(soc) is not int and type(soc) is not float)
        or not 0 <= soc <= 100
        or stable < 30
        or pump
        or load >= 3000
        or swing >= 100
        or lag > 5
        or rate <= 0
    ):
        return original
    # Only actual AC charging below the SOC knee can reduce the margin.
    credit = min(free, absorbed, 1500) * max(0, min(1, (95 - soc) / 10))
    guard = max(100, load * 0.25) + 50 * lag + min(200, 15000 / rate)
    return min(original, max(target, 50, ceil(guard - credit * 0.1)))


class AdaptiveRecovery:
    window: deque[Phases]
    loads: deque[int]
    context: tuple[int, int, int] | None
    watts: int | None

    def __init__(
        self,
        rating: int,
        responsive: bool = False,
        gradient: float = 0.5,
        delay: int = 2,
        anticipate: bool = False,
    ) -> None:
        self.anticipate = anticipate
        self.responsive = responsive
        self.rate = rating * gradient / 100
        self.delay = delay
        self.window = deque(maxlen=30)
        self.history = ResponseHistory(rating)
        self.loads = deque(maxlen=6)
        self.reset()

    def reset(self) -> None:
        self.risk = DropRisk() if self.anticipate else None
        self.history.reset()
        self.loads.clear()
        self.window.clear()
        self.relaxed = self.steady = False
        self.context = self.watts = None

    def observe(self, now: int, f: Feedback, e: Evidence, readback: int) -> int:
        assert f.ve is not None
        context = (f.mode, f.setpoint, f.ve.active_input)
        if self.context != context or now != self.history.last + 1:
            self.reset()
        self.context = context
        self.history.observe(now, f.pv, f.available, readback)
        self.loads.append(e.load_cap_w)
        free = max(0, e.charge_w - e.mppt_reserve)
        down = self.history.summary("down")
        # A measured slow reduction adds the time to shed one normal step.
        lag = self.history.lag
        if down["count"]:
            lag = max(lag, down["delay_s"] + 600 / down["w_per_s"])
        self.watts = reserve(
            f.setpoint, e.load_cap_w, free, max(self.loads) - min(self.loads), lag
        )
        # A CCL is permission, not actual absorption. Do not count MPPT
        # watts as an AC sink or spend capacity while the battery discharges.
        absorbed = min(free, max(0, f.battery - e.mppt_used))
        if self.responsive:
            # Reconstruct gross demand before looking for phase changes. Use
            # the most exposed phase even in Total, including load transfers.
            loads = tuple(w + f.pv / 3 for w in f.ve.output)
            self.window.append((*loads, e.load_cap_w, free))
            swing = max(max(xs) - min(xs) for xs in zip(*self.window))
            # A 3 kW three-phase compressor cannot be excluded at ~1 kW
            # per phase. This is a risk proxy, not appliance identification.
            pump = min(loads) >= 900
            original = self.watts
            self.watts = responsive_reserve(
                original,
                f.setpoint,
                soc=f.soc,
                free=free,
                absorbed=absorbed,
                load=e.load_cap_w,
                swing=swing,
                stable=len(self.window),
                lag=max(self.delay, self.history.lag, down["delay_s"] or 0),
                rate=min(self.rate, down["w_per_s"] or self.rate),
                pump=pump or down["confidence"] == "changed",
            )
            self.relaxed = self.watts < original
            self.steady = (
                len(self.window) == 30
                and swing < 100
                and not pump
                and e.load_cap_w < 3500
                and down["confidence"] != "changed"
                and (type(f.soc) is int or type(f.soc) is float)
                and 0 <= f.soc <= 100
                and f.battery < -200
                and max(self.delay, self.history.lag, down["delay_s"] or 0) <= 5
            )
            if self.risk:
                margin = self.risk.observe(
                    now,
                    loads,
                    f.soc,
                    min(self.rate, down["w_per_s"] or self.rate),
                    max(self.delay, down["delay_s"] or 0),
                )
                self.watts = max(self.watts, margin)
                # Brief charging after a drop can vanish when SOC reaches 100%.
                if now < self.risk.hold_until:
                    absorbed = 0
        return max(0, int(e.load_cap_w + absorbed - self.watts))

    def diagnostics(self, reason: str) -> Row:
        return dict(
            reason=reason,
            reserve_w=self.watts,
            response={k: self.history.summary(k) for k in ("up", "down")},
        )


class DropRisk:
    """Recognize repeated balanced switching edges, without future samples."""

    previous: Phases | None
    cycles: deque[int]
    on: int | None
    size: float | None

    def __init__(self) -> None:
        self.previous = self.on = self.size = None
        self.cycles = deque(maxlen=2)
        self.drop = self.margin = 0
        self.hold_until = -1
        self.due = False

    def observe(
        self, now: int, loads: Phases, soc: float | None, rate: float, delay: int
    ) -> int:
        previous, self.previous = self.previous, loads
        self.due = False
        self.margin = 0
        # Common demand is an upper estimate of a switchable balanced load.
        self.drop = int(3 * min(loads)) if min(loads) >= 900 else 0
        if previous is not None:
            change = [a - b for a, b in zip(loads, previous)]
            step = sum(change)
            if min(map(abs, change)) >= 800 and max(change) - min(change) <= 200:
                if step > 0:
                    if self.on is not None or (
                        self.size and abs(step - self.size) > 0.1 * self.size
                    ):
                        self.cycles.clear()
                    self.on, self.size = now, step
                elif self.on is not None and self.size is not None:
                    duration = now - self.on
                    if (
                        abs(step + self.size) <= 0.1 * self.size
                        and 30 <= duration <= 7200
                    ):
                        self.cycles.append(duration)
                    else:
                        self.cycles.clear()
                    self.on = None
        if self.on is not None and self.size is not None:
            age = now - self.on
            if age > 7200 or min(loads) < self.size / 3 - 200:
                self.on = None
                self.cycles.clear()
            elif len(self.cycles) == 2 and max(self.cycles) <= 1.1 * min(self.cycles):
                lead = ceil(self.size / rate + delay + 5)
                self.due = min(self.cycles) - lead <= age <= max(self.cycles) + 5
        if self.drop and (type(soc) is int or type(soc) is float) and 95 < soc <= 100:
            # A learned window gets a stronger margin than a first-seen load.
            fraction = 0.75 if self.due else 0.35
            # Avoid restarting a delayed inverter ramp on every tiny SOC change.
            self.margin = ceil(self.drop * fraction * (soc - 95) / 5 / 250) * 250
        if previous and (type(soc) is int or type(soc) is float) and 95 < soc <= 100:
            lost = sum(previous) - sum(loads)
            if lost >= 2400:
                self.hold_until = now + ceil(lost / rate + delay)
        return self.margin
