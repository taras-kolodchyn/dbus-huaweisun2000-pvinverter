"""Causal, AC-Out recovery experiment for the synthetic plant only."""

from __future__ import annotations

from collections import deque
from math import ceil
from typing import NamedTuple, TYPE_CHECKING

from ess_feedback import grid_import, placement_room
from ess_response import identify, TOLERANCE

if TYPE_CHECKING:
    from ess_adaptive import AdaptiveRecovery
    from ess_feedback import Feedback
    from simulation_types import Phases, Row

# Experimental horizons in one-second observations.
MAX_AGE = 60
LOOKBACK = 6
HORIZON = 6


class _ResponseBounds(NamedTuple):
    rate: float
    delay: float
    lag: float
    ceiling: float


class PowerForecast:
    """Fit an acknowledged rise, then forecast the next step from current data."""

    trace: deque[Row]
    samples: deque[Feedback]
    context: tuple[object, ...] | None

    def __init__(self, rating: int, adaptive: AdaptiveRecovery | None = None) -> None:
        self.adaptive = adaptive
        self.reason = "waiting"
        self.rating = rating
        self.reset()

    def reset(self) -> None:
        self.context = self.fit = self.decision = None
        self.pending = None
        self.trace = deque(maxlen=MAX_AGE + 2)
        self.samples = deque(maxlen=LOOKBACK)

    def observe(self, now: int, f: Feedback | None, readback: int | None) -> None:
        # The caller supplies only the coherent samples accepted by grid_demand.
        self.decision = None
        self.reason = "no-recovery-feedback"
        if f is None or readback is None:
            self.reset()
            return
        ve = f.ve
        assert ve is not None
        context = (
            f.mode,
            f.position,
            ve.active_input,
            f.setpoint,
            ve.discharge_limit,
            ve.charge_limit,
            ve.mppt,
            ve.priority,
            f.available,
        )
        if self.context != context or not self.trace or self.trace[-1]["t"] != now - 1:
            self.reset()
        self.context = context
        self.samples.append(f)
        self.trace.append(
            dict(
                t=now,
                pv_w=f.pv,
                available_w=f.available,
                readback_w=readback,
                command_w=None,
            )
        )
        self.reason = "eligible" if self.fit else "no-confirmed-rate"
        if self.fit and (
            now - self.fit["t"] > MAX_AGE or not self.matches(now, f.pv, readback)
        ):
            self.reason = (
                "expired" if now - self.fit["t"] > MAX_AGE else "response-changed"
            )
            self.reset()
            return
        if (
            f.pv != readback
            or len(self.trace) < 3
            or self.trace[-2]["pv_w"] != readback
        ):
            return
        # Reuse the offline estimator on the prefix available at this tick.
        # A short, clipped rise provides no independent slew measurement.
        steps = identify(list(self.trace), self.rating)["steps"]
        if not steps:
            return
        step = steps[-1]
        if step["status"] != "settled" or step.get("direction") != "up":
            return
        if step.get("slope_samples", 0) < 2:
            return
        if self.fit and (
            abs(step["w_per_s"] - self.fit["w_per_s"]) > self.fit["w_per_s"] * 0.1
            or abs(step["delay_s"] - self.fit["delay_s"]) > 1
        ):
            self.reset()
            return
        self.fit = step
        self.reason = "eligible"

    def matches(self, now: int, pv: float, readback: int) -> bool:
        # Even a short rise that cannot identify a new rate can falsify one.
        if not self.pending:
            return True
        start, base, target = self.pending
        age = now - start
        expected = min(
            target, base + max(0, age - self.fit["delay_s"]) * self.fit["w_per_s"]
        )
        register = target if age >= self.fit["readback_s"] else base
        return readback == register and abs(pv - expected) <= TOLERANCE

    def sent(self, cmd: int | None, result: str) -> None:
        if cmd is None or not self.trace:
            return
        row = self.trace[-1]
        if result != "ack" or cmd < row["readback_w"]:
            self.reset()
        elif cmd > row["readback_w"]:
            row.update(command_w=cmd, result=result)
            if self.fit:
                self.pending = (row["t"], row["pv_w"], cmd)

    def suggest(self, request: int, limit: int) -> int | None:
        if not self.fit or len(self.samples) < 3:
            return None
        self.reason = "not-settled"
        f = self.samples[-1]
        if any(
            r["readback_w"] != limit or r["pv_w"] != limit
            for r in list(self.trace)[-3:]
        ):
            return None
        # Output excludes PV on AC-Out. Reconstruct each household phase
        # before estimating a downward trend, so rising PV is not a load drop.
        loads = [tuple(w + s.pv / 3 for w in s.ve.output) for s in self.samples]
        fall = tuple(
            max(0, max(a[i] - b[i] for a, b in zip(loads, loads[1:]))) for i in range(3)
        )
        self.reason = "load-falling"
        if max(fall) > 50:
            return 0
        bounds = self._response_bounds(self.fit)
        if bounds is None:
            return None
        # Do not assume that increasing demand or future charging permission
        # will absorb PV. Reserve one full response horizon for falling loads.
        future = tuple(max(0, w - HORIZON * v) for w, v in zip(loads[-1], fall))
        charge = max(0, f.ve.charge_limit - f.ve.mppt)
        discharge = min(max(0, -s.battery) for s in list(self.samples)[-3:])
        imported = grid_import(f.mode, f.grid) - f.setpoint
        # Keep the usual hold if even a normal step cannot settle within
        # one five-second ESS interval. A slow ramp leaves more PV exposed
        # to a sudden load rejection.
        self.reason = "slow-response"
        if (
            bounds.lag + self.rating * 0.02 / bounds.rate > HORIZON - 1
            or imported < 0
            or discharge <= TOLERANCE
        ):
            return None
        self.reason = "no-headroom"
        step = int(
            min(
                request - limit,
                bounds.ceiling,
                bounds.rate * (HORIZON - bounds.lag),
                f.available - limit,
                discharge + imported,
                sum(future) + charge - f.setpoint - limit,
            )
        )
        if f.mode == 2:
            weakest = int(3 * min(future) - f.setpoint)
            if limit < weakest:
                step = min(step, weakest - limit)
        if step <= 0:
            return 0
        return self._project(f, limit, step, bounds, loads[-1], fall, charge)

    def _project(
        self,
        f: Feedback,
        limit: int,
        proposed: int,
        bounds: _ResponseBounds,
        loads: Phases,
        fall: Phases,
        charge: float,
    ) -> int:
        # Test the AC/DC bus at the present and projected loads. When the
        # weakest phase is already covered by PV, Quattro transfers matter.
        from quattro_balance import balance

        step = placement_room(f, proposed, self.rating)
        if not step:
            return 0
        rate, delay = bounds.rate, bounds.delay
        ve = f.ve
        assert ve is not None
        trajectory = []
        for t in range(1, HORIZON + 1):
            watts = limit + min(step, max(0, t - delay) * rate)
            projected = tuple(max(0, w - t * v) for w, v in zip(loads, fall))
            flow = balance(
                f.mode,
                1,
                projected,
                watts,
                ve.targets,
                ve.discharge_limit,
                charge=ve.charge_limit,
                mppt=ve.mppt,
                priority=ve.priority,
            )
            if (
                grid_import(f.mode, flow.grid) < f.setpoint - 1e-6
                or flow.battery < f.battery - 1e-6
            ):
                return 0
            trajectory.append(watts)
        assert self.fit is not None
        self.reason = "eligible"
        self.decision = dict(
            step_w=step,
            rate_w_s=rate,
            delay_s=delay,
            readback_s=self.fit["readback_s"],
            load_drop_w_s=sum(fall),
            charge_room_w=charge,
            settle_s=ceil(delay + step / rate),
            pv_w=trajectory,
        )
        return step

    def _response_bounds(self, fit: Row) -> _ResponseBounds | None:
        rate = fit["w_per_s"]
        delay = fit["delay_s"]
        lag = max(delay, fit["readback_s"])
        ceiling = self.rating * 0.1
        if self.adaptive:
            history = self.adaptive.history
            up, down = history.summary("up"), history.summary("down")
            if "changed" in (up["confidence"], down["confidence"]):
                self.reason = "response-changed"
                return None
            if not up["count"]:
                self.reason = "no-confirmed-rate"
                return None
            lag = max(lag, history.lag)
            rate = min(rate, up["w_per_s"])
            delay = max(delay, up["delay_s"])
            if up["confidence"] != "repeated" or not down["count"]:
                ceiling = self.rating * 0.05
            if down["count"]:
                ceiling = min(ceiling, down["w_per_s"] * max(0, HORIZON - lag))
        return _ResponseBounds(rate, delay, lag, ceiling)


def evaluate(rows: list[Row]) -> Row:
    """Score saved one-second predictions without crossing a gap or a new command."""
    scheduled = excluded = 0
    errors = []
    for i, r in enumerate(rows):
        if not r.get("forecast"):
            continue
        scheduled += 1
        trajectory = r["forecast"]["pv_w"]
        count = 0
        for j, estimate in enumerate(trajectory, 1):
            if i + j >= len(rows):
                break
            actual = rows[i + j]
            if actual["t"] != r["t"] + j or actual.get("pv_w") is None:
                break
            errors.append(abs(actual["pv_w"] - estimate))
            count += 1
            # A new command is sent after this observation.
            if actual["command"] is not None and actual["command"] != r["command"]:
                break
        excluded += len(trajectory) - count
    return dict(
        scheduled=scheduled,
        samples=len(errors),
        excluded=excluded,
        mae_w=sum(errors) / len(errors) if errors else None,
        peak_error_w=max(errors, default=None),
    )


def recovery_time(rows: list[Row]) -> int | None:
    """Seconds to sustained discharge cessation in a contiguous one-second window."""
    end = max((i + 1 for i, r in enumerate(rows) if r["battery_w"] < -1), default=0)
    return end if len(rows) - end >= 5 else None
