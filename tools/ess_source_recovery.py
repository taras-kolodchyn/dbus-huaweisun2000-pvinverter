"""Source-specific recovery experiment for the in-memory AC fault model only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ess_response import TIMEOUT, TOLERANCE
from ess_watchdog import Plan, Recovery
from simulate_venus_ess import VenusPlanner

if TYPE_CHECKING:
    from ess_feedback import Feedback
    from ess_forecast import PowerForecast


class OutputMonitor:
    """Count observed samples, never elapsed outage time or inferred AC power."""

    progress: tuple[int, float] | None
    rise: tuple[int, int] | None
    last_output: tuple[int, float, int] | None
    best: float | None

    def __init__(self) -> None:
        self.best = None
        self.stalled = 0
        self.last_output = None
        self.rises = 0
        self.rise = None
        self.progress = None

    def cancel_rise(self) -> None:
        self.rise = self.progress = None

    def track_rise(self, old: int, new: int) -> None:
        self.rise = (old, new) if new > old else None
        self.progress = None

    def stalled_rise(
        self, now: int, readback: int, power: float, available: float | None
    ) -> int | None:
        """Return the previous cap after a confirmed but unresponsive rise."""
        if not self.rise:
            return None
        old, target = self.rise
        if readback != target or available is None or available < target:
            self.progress = None
            return None
        if power >= target - TOLERANCE:
            self.cancel_rise()
        elif self.progress is None or power > self.progress[1] + TOLERANCE:
            self.progress = (now, power)
        elif now - self.progress[0] >= TIMEOUT:
            self.cancel_rise()
            return old
        return None

    def rising_above_limit(self, now: int, power: float, limit: int) -> bool:
        last = self.last_output
        self.last_output = (now, power, limit)
        if (
            last
            and last[0] == now - 1
            and last[2] == limit
            and power > max(limit, last[1]) + TOLERANCE
        ):
            self.rises += 1
        else:
            self.rises = 0
        return self.rises >= 2

    def stalled_above_limit(self, power: float, limit: int) -> bool:
        if power <= limit + TOLERANCE:
            self.best = None
            self.stalled = 0
        elif self.best is None or power < self.best - TOLERANCE:
            self.best = power
            self.stalled = 0
        else:
            self.stalled += 1
        return self.stalled >= TIMEOUT


class SourceRecovery:
    """Decide the request *before* planning a command or recording its intent.

    The simulated pre-event connection is a known grid. Losing source evidence
    revokes that privilege. After an outage only the intent journal survives.
    """

    record: str | None
    last: int | None
    planner: VenusPlanner | None
    samples: list[int]
    last_proposal: int | None
    previous: tuple[int, int] | None

    GRID_SAMPLES = 3
    CONFIRM_S = 3

    def __init__(
        self,
        device: str,
        ceiling: int,
        ttl: int,
        *,
        proposal_gap: int = 1,
        grid_hold: int | str = "placement",
        dongle_guard: bool = False,
        forecast: PowerForecast | None = None,
    ) -> None:
        if type(proposal_gap) is not int or not 1 <= proposal_gap <= 6:
            raise ValueError("Expected 1..6 seconds between fresh proposals")
        self.proposal_gap = proposal_gap
        self.grid_hold = grid_hold
        self.forecast = forecast
        self.device = device
        self.ceiling = ceiling
        self.bound = ceiling
        self.ttl = ttl
        self.record = None
        self.last = None
        self.monitor = OutputMonitor() if dongle_guard else None
        self.block_reason = "conflict"
        self._disconnect()
        self._start(0, ceiling)
        self.grid = True

    def _disconnect(self) -> None:
        if self.monitor:
            self.monitor.cancel_rise()
        self.planner = None
        self.grid = False
        self.samples = []
        self.last_proposal = None
        self.previous = None

    def _start(self, now: int, readback: int) -> None:
        self.planner = VenusPlanner(
            self.ceiling,
            self.ceiling,
            self.CONFIRM_S,
            self.ttl,
            rise_hold=self.grid_hold,
            allow_zero=True,
        )
        self.planner.guard.forecast = self.forecast
        self.planner.tick(now, readback)

    def _block(self, reason: str | None = None) -> Plan:
        if reason:
            self.block_reason = reason
        self.record = json.dumps({"blocked": True})
        self._disconnect()
        return Plan(None, None, self.block_reason)

    def check_write(self, result: str, command: int, readback: int) -> Plan | None:
        if self.monitor is None:
            return None
        if result == "refused":
            return self._block("write-refused")
        if result == "lost-ack" and command == readback:
            # Reading the same value again cannot establish a new expiry.
            return self._block("unknown-renewal")
        return None

    def _recover(self, now: int, readback: int) -> Plan | None:
        # Use the existing journal schema and age bounds, but never ask the
        # generic recovery routine to release a cap to establish ownership.
        self.bound = self.ceiling
        if self.record is not None:
            journal = Recovery(
                self.record,
                self.device,
                self.ceiling,
                self.CONFIRM_S,
                self.ttl,
                allow_zero=True,
            )
            if journal.blocked:
                return self._block()
            entry = journal.entry
            age = now - entry["sent"]
            release = entry["released"].get("40126")
            if not 0 <= age <= journal.max_age:
                return self._block()
            if release is not None:
                if release > now or readback != self.ceiling:
                    return self._block()
            else:
                self.bound = entry["limit"]
                if readback != self.bound and not (
                    self.ttl and age >= self.ttl and readback == self.ceiling
                ):
                    return self._block()
        elif readback != self.ceiling:
            return self._block()
        consecutive = self.previous == (now - 1, readback)
        self.previous = (now, readback)
        if not consecutive:
            return Plan(None, None, "checking")
        self._start(now, readback)
        if (not self.ttl or self.monitor is not None) and readback < self.ceiling:
            # A reconnect is not a fresh command. Keep the actual send time
            # for renewal scheduling, after checking journal and readback.
            assert self.planner is not None
            self.planner.last_command = (entry["sent"], readback)
        return None

    def tick(
        self,
        now: int,
        request: int | None,
        readback: int | None,
        *,
        source: str | None,
        recovering: bool = False,
        power: float | None = None,
        identity_ok: bool = True,
        feedback: Feedback | None = None,
    ) -> Plan:
        blocked = self._prepare(now, readback, identity_ok)
        if blocked is not None:
            return blocked
        assert readback is not None

        if self.monitor is not None:
            if (
                type(power) is not float and type(power) is not int
            ) or not 0 <= power <= self.ceiling:
                return self._block()
            if readback == self.bound and self.monitor.rising_above_limit(
                now, power, readback
            ):
                return self._block("ac-rising")
            if readback == self.bound and self.monitor.stalled_above_limit(
                power, readback
            ):
                return self._block("ac-stalled")

            if source != "grid":
                self.monitor.cancel_rise()
            rollback = self.monitor.stalled_rise(
                now, readback, power, feedback.available if feedback else None
            )
            if rollback is not None:
                request = min(rollback, request if request is not None else rollback)
                source = "rise-stalled"
        return self._plan_request(
            now, source, request, readback, recovering, power, feedback
        )

    def _plan_request(
        self,
        now: int,
        source: str | None,
        request: int | None,
        readback: int,
        recovering: bool,
        power: float | None,
        feedback: Feedback | None,
    ) -> Plan:
        request, reason = self._demand(now, source, request, readback, recovering)
        assert self.planner is not None
        if request is not None and not self.planner.request(request):
            # A 60 s ESS lease defers cuts while awaiting confirmation. A
            # matching sample here already confirms the preceding command.
            if not self.grid and request < self.bound == readback:
                self._start(now, readback)
                self.planner.request(request)
        plan = self.planner.tick(
            now,
            readback,
            power=power,
            feedback=feedback if self.grid and source == "grid" else None,
        )
        if plan.state == "unconfirmed":
            return self._block()
        if plan.state == "confirming":
            return plan
        if (
            self.monitor
            and plan.command_watts is not None
            and plan.command_watts != readback
        ):
            self.monitor.track_rise(readback, plan.command_watts)
        self._remember(now, readback, plan)
        return plan._replace(state=reason) if reason else plan

    def _prepare(
        self, now: int, readback: int | None, identity_ok: bool
    ) -> Plan | None:
        if identity_ok is not True:
            return self._block("identity-mismatch")
        if (
            type(now) is not int
            or now < 0
            or (self.last is not None and now <= self.last)
        ):
            return self._block()
        if self.last is not None and now != self.last + 1:
            self._disconnect()
        self.last = now
        if readback is None:
            self._disconnect()
            return Plan(None, None, "offline")
        if type(readback) is not int or not 0 <= readback <= self.ceiling:
            return self._block()
        if self.planner is None:
            checking = self._recover(now, readback)
            if checking is not None:
                return checking
        elif self.planner.last_command is None and readback != self.ceiling:
            return self._block()
        return None

    def _demand(
        self,
        now: int,
        source: str | None,
        request: int | None,
        readback: int,
        recovering: bool,
    ) -> tuple[int | None, str | None]:
        if type(request) is not int or not 0 <= request <= self.ceiling:
            request = None
        reason = None
        if source != "grid":
            self.grid = False
        # SetValue can be slower than the one-second synthetic GX samples.
        # Never count ticks without a call or retain evidence across a gap.
        if source != "grid" or (
            self.last_proposal is not None
            and now - self.last_proposal > self.proposal_gap
        ):
            self.samples.clear()
        if source == "grid" and not self.grid and request is not None:
            self.last_proposal = now
            self.samples.append(request)
            self.samples = self.samples[-self.GRID_SAMPLES :]
            # A fresh planner may raise the protected limit only after the
            # previous command has been confirmed and grid data is continuous.
            if len(self.samples) == self.GRID_SAMPLES and readback == self.bound:
                self.grid = True
                request = min(self.samples)
                if request > self.bound:
                    self._start(now, readback)
                reason = "grid-handoff"

        if not self.grid:
            return self._protected_demand(source, request, readback, recovering)
        return request, reason

    def _protected_demand(
        self, source: str | None, request: int | None, readback: int, recovering: bool
    ) -> tuple[int | None, str | None]:
        target: int | None
        if source == "generator":
            target, reason = 0, "generator-zero"
        elif source in ("charge-cut", "rise-stalled"):
            target, reason = request, source
        elif source == "island":
            if request is None and not recovering:
                target, reason = 0, "island-zero"
            else:
                target, reason = request, "island-hold"
        elif source == "grid":
            target, reason = request, "grid-check"
        else:
            target, reason = 0, "unknown-zero"
        # Explicit protective demand, independent of the grid ESS timeout.
        # Never promote a looser readback after modeled timer expiry.
        request = min(
            self.bound, readback, target if target is not None else self.bound
        )
        return request, reason

    def _remember(self, now: int, readback: int, plan: Plan) -> None:
        cmd = plan.command_watts
        if cmd is not None and cmd < self.ceiling:
            self.record = Recovery.checkpoint(
                self.device, self.ceiling, cmd, now, self.ttl, allow_zero=True
            )
        elif cmd == self.ceiling and self.record is not None:
            entry = json.loads(self.record)
            entry["released"]["40126"] = now
            self.record = json.dumps(entry)
        elif readback == self.ceiling and plan.target_watts in (None, self.ceiling):
            self.record = None
        self.bound = cmd if cmd is not None else readback
