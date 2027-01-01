"""Opt-in AC-Out experiments. Only past, checked lab observations are used."""

from collections import deque
from math import ceil

from ess_response import identify


class ResponseHistory:
    """Bounded direction-specific evidence. A clipped rise cannot prove a rate."""

    def __init__(self, rating):
        self.rating = rating
        self.reset()

    def reset(self):
        self.last = -1
        self.rows = deque(maxlen=122)
        self.steps = deque(maxlen=16)
        self.changed = set()
        self.pending = False

    def observe(self, now, pv, available, readback):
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

    def sent(self, cmd, result):
        if cmd is None or not self.rows:
            return
        if result != "ack":
            self.reset()
            return
        if cmd != self.rows[-1]["readback_w"]:
            self.rows[-1].update(command_w=cmd, result=result)
            self.pending = True

    @property
    def lag(self):
        return max(
            (max(s["readback_s"], s.get("delay_s", 0)) for s in self.steps), default=0
        )

    def summary(self, direction):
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


def reserve(setpoint, load, free, swing, lag):
    """Synthetic PV headroom in W, independent of the actual ESS setpoint."""
    large = min(1500, load * 0.1) if load >= 5000 else 0
    uncertain = min(500, max(200, swing)) if swing >= 100 else 0
    no_room = 500 if free < 500 else 0
    delay = 150 * max(0, lag - 1)
    return max(setpoint, min(2000, ceil(max(large, no_room, 50) + uncertain + delay)))


class AdaptiveRecovery:
    def __init__(self, rating):
        self.history = ResponseHistory(rating)
        self.loads = deque(maxlen=6)
        self.reset()

    def reset(self):
        self.history.reset()
        self.loads.clear()
        self.context = self.watts = None

    def observe(self, now, f, e, readback):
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
        return max(0, int(e.load_cap_w + absorbed - self.watts))

    def diagnostics(self, reason):
        return dict(
            reason=reason,
            reserve_w=self.watts,
            response={k: self.history.summary(k) for k in ("up", "down")},
        )
