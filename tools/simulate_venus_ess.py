"""Offline Venus OS 3.90 ESS scenarios with optional local plant calibration."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    from dbus_huaweisun2000_pvinverter.power_limiter import Decision
    from collections.abc import Iterator, Sequence
    from ess_feedback import Feedback
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402

from ess_feedback import ADAPTIVE_MODES, HOLDS, ResponseGuard  # noqa: E402
from ess_watchdog import (  # noqa: E402
    ESS_TIMEOUT as ESS_TIMEOUT,
    DEVICE_TIMERS as DEVICE_TIMERS,
    Plan,
    Recovery,
    Watchdog,
    validate_timer,
)

SCENARIOS = (
    "silence",
    "disconnect",
    "late-disconnect",
    "refusal",
    "hang",
    "reboot",
    "conflict",
    "lost-ack",
)
RAMP_MODES = ("restart", "continue")


def ess_request(loads: Sequence[int], regulation: str, max_watts: int) -> int:
    """Illustrate a full battery, no other source and symmetric three-phase PV."""
    if len(loads) != 3 or any(type(w) is not int or w < 0 for w in loads):
        raise ValueError("Expected three non-negative whole-watt loads")
    if regulation == "per-phase":
        return min(max_watts, 3 * min(loads))
    if regulation == "total":
        return min(max_watts, sum(loads))
    raise ValueError("Unknown regulation mode")


class VenusPlanner:
    """Plan one total power limit, with feedback at one-second intervals.

    An old readback can persist briefly. An unrelated value or a confirmation
    timeout blocks new commands for the rest of the run.
    """

    last_request: tuple[int, int] | None
    last_command: tuple[int, int] | None
    pending: float | None
    group_floor: int | None
    limiter: PowerLimiter | None
    previous: int | None
    renew_until: int | None
    change_until: int | None

    def __init__(
        self,
        max_watts: int,
        ceiling_watts: int,
        confirmation_seconds: int = 3,
        device_ttl: int = 10,
        *,
        release_margin: int | None = None,
        min_interval: int = 3,
        rise_hold: int | str = 30,
        allow_zero: bool = False,
    ) -> None:
        if type(max_watts) is not int or max_watts <= 0:
            raise ValueError("Expected a positive integer rating")
        if type(ceiling_watts) is not int or not 0 <= ceiling_watts <= max_watts:
            raise ValueError("Expected an integer ceiling within the rating")
        self.device_ttl = validate_timer(device_ttl, allow_zero=allow_zero)
        if type(confirmation_seconds) is not int or not 1 <= confirmation_seconds <= 5:
            raise ValueError("Confirmation window must be 1 to 5 seconds")
        if release_margin is None:
            release_margin = confirmation_seconds
        if type(release_margin) is not int or not 0 <= release_margin <= 5:
            raise ValueError("Release margin must be 0 to 5 seconds")
        if type(min_interval) is not int or not 1 <= min_interval <= 5:
            raise ValueError("Small-change interval must be 1 to 5 seconds")
        if rise_hold not in ADAPTIVE_MODES and (
            type(rise_hold) is not int or rise_hold not in HOLDS
        ):
            raise ValueError("Unsupported rise policy")
        self.adaptive = rise_hold in ADAPTIVE_MODES
        self.hold = rise_hold if isinstance(rise_hold, int) else 0
        self.guard = ResponseGuard(max_watts, placement=rise_hold == "placement")
        self.limit = ceiling_watts
        self.release_margin = release_margin
        self.min_interval = min_interval
        self.small_change = max_watts // 1000
        self.last_request = self.group_floor = None
        self.max_watts = max_watts
        self.ceiling = ceiling_watts
        self.limiter = None
        self.last_command = None
        self.confirmation_seconds = confirmation_seconds
        self.previous = None
        self.renew_until = None
        self.change_until = None
        self.pending = None
        self.blocked = False
        self.online = False

    def request(self, watts: float) -> bool:
        """Accept every valid SetValue, even when equal to the last readback."""
        if (
            self.blocked
            or not self.online
            or type(watts) not in (int, float)
            or not 0 <= watts <= self.max_watts
        ):
            return False
        if (
            self.device_ttl == ESS_TIMEOUT
            and self.previous is not None
            and self.last_command is not None
            and int(watts) < self.last_command[1]
        ):
            # A full 60-second device lease cannot start on a later tick. The
            # caller must retry a tighter request after the pending readback.
            return False
        # Never let a rebound hide a same-tick cut in the adaptive experiment.
        if self.adaptive and self.pending is not None:
            watts = min(self.pending, watts)
        self.pending = watts
        return True

    def _filter(self, now: int, request: float | None) -> float | None:
        """Leave room for a burst of tiny decreases without exceeding a request.

        Allow up to 0.1% of rating per remaining one-second tick. The normal
        rise hold applies when this reserve turns out to be unnecessary.
        """
        if request is None or self.min_interval == 1:
            return request
        last = self.last_request
        watts = int(request)
        self.last_request = (now, watts)
        reserve = self.small_change * (self.min_interval - 1)
        if (
            last is not None
            and now - last[0] < self.min_interval
            and 0 < watts < last[1] <= self.ceiling
            and last[1] - watts <= self.small_change
        ):
            if (
                self.group_floor is None
                or not watts - reserve <= self.group_floor <= watts
            ):
                self.group_floor = max(1, watts - reserve)
            return self.group_floor
        # A repeated input is a heartbeat, not a new burst. Pass it through
        # so a sustained plateau can still start the ordinary 30 s rise hold.
        if self.group_floor is not None and not (
            self.group_floor <= watts <= self.group_floor + reserve + self.small_change
        ):
            self.group_floor = None
        return request

    def tick(
        self,
        now: int,
        readback_watts: int | None,
        *,
        feedback: Feedback | None = None,
        power: float | None = None,
    ) -> Plan:
        request_watts, self.pending = self.pending, None
        self.online = (
            type(readback_watts) is int and 0 <= readback_watts <= self.max_watts
        )
        if not self.online:
            self.limiter = self.last_command = self.renew_until = None
            self.change_until = None
            self.last_request = self.group_floor = None
            self.previous = None
            self.guard.reset()
            self.limit = self.ceiling
            return Plan(None, None, "offline")
        assert readback_watts is not None
        waiting = self._check_readback(now, readback_watts)
        if self.blocked:
            return Plan(None, None, "unconfirmed")

        if self.limiter is None:
            if request_watts is None:
                if waiting and self.last_command is not None:
                    return Plan(self.last_command[1], None, "confirming")
                return Plan(None, None, "idle")
            # A new call while release is in flight starts a fresh lease. Keep
            # its target, but only dispatch once the release has been observed.
            self.limiter = PowerLimiter(
                self.max_watts,
                ceiling_watts=self.ceiling,
                timeout_seconds=ESS_TIMEOUT - self.release_margin,
                hold_seconds=self.hold,
            )

        decision, coalesced = self._update_limit(
            now, request_watts, readback_watts, feedback, power, waiting
        )
        if waiting:
            return Plan(decision.limit_watts, None, "confirming")
        return self._plan_command(
            now, readback_watts, request_watts, decision, coalesced
        )

    def _plan_command(
        self,
        now: int,
        readback_watts: int,
        request_watts: float | None,
        decision: Decision,
        coalesced: bool,
    ) -> Plan:
        target = decision.limit_watts
        assert self.change_until is not None and self.renew_until is not None
        state = "coalesced" if coalesced else decision.reason
        command = None
        if (
            target < self.ceiling
            and target != readback_watts
            and (
                now > self.change_until
                or (self.device_ttl <= ESS_TIMEOUT and now > self.renew_until)
            )
        ):
            # A held rise must leave time both for its own readback and
            # for the release. A short device lease must still fit as well.
            return Plan(readback_watts, None, "hold")
        if target != readback_watts:
            command = target
        elif target < self.ceiling and self.device_ttl:
            age = now - self.last_command[0] if self.last_command else self.device_ttl
            if self.device_ttl <= ESS_TIMEOUT:
                renew = now <= self.renew_until and (
                    age >= self.device_ttl // 2
                    or (
                        now == self.renew_until
                        and (
                            self.device_ttl < ESS_TIMEOUT or age >= self.release_margin
                        )
                    )
                )
            else:
                renew = (
                    request_watts is not None and age + ESS_TIMEOUT > self.device_ttl
                )
            if renew:
                command = target
                state = "renew"
        if command is not None:
            self.last_command = (now, command)
            self.previous = readback_watts if command != readback_watts else None
        if decision.reason == "fallback":
            self.limiter = None
        return Plan(target, command, state)

    def _update_limit(
        self,
        now: int,
        request_watts: float | None,
        readback_watts: int,
        feedback: Feedback | None,
        power: float | None,
        waiting: bool,
    ) -> tuple[Decision, bool]:
        assert self.limiter is not None
        filtered = self._filter(now, request_watts)
        coalesced = filtered != request_watts
        if self.adaptive or feedback is not None:
            guarded = self.guard.filter(
                now,
                None if filtered is None else min(int(filtered), self.ceiling),
                self.limit,
                readback_watts,
                power,
                feedback,
                waiting,
            )
            if self.adaptive:
                filtered = guarded
        decision = self.limiter.update(now, filtered)
        self.limit = decision.limit_watts
        if decision.reason == "fallback":
            self.guard.reset()
        if decision.reason in ("raise", "fallback"):
            self.group_floor = None
        if request_watts is not None:
            # Short timers can be aligned to the ESS deadline. Longer timers
            # require explicit release and may only renew on a fresh request.
            self.renew_until = now + ESS_TIMEOUT - self.device_ttl
            self.change_until = (
                now + ESS_TIMEOUT - self.release_margin - self.confirmation_seconds
            )
        return decision, coalesced

    def _check_readback(self, now: int, readback_watts: int) -> bool:
        """Reconcile expiry and confirmation, returning whether to defer dispatch."""
        waiting = False
        if self.last_command and readback_watts != self.last_command[1]:
            age = now - self.last_command[0]
            if readback_watts == self.previous and age < self.confirmation_seconds:
                waiting = True
            elif (
                self.device_ttl
                and age >= self.device_ttl
                and readback_watts == self.ceiling
            ):
                self.last_command = None
            else:
                self.blocked = True
        else:
            self.previous = None
        return waiting


class Supervisor:
    """Keep the model journal separate from the replaceable ESS planner."""

    policy: Row
    record: str | None
    planner: VenusPlanner | None
    recovery: Recovery | None
    accepted: float | None
    deadline: int | None
    confirmed_at: int | None

    def __init__(
        self,
        device: str,
        rating: int,
        ceiling: int,
        confirmation_seconds: int,
        device_ttl: int = 10,
        *,
        release_margin: int | None = None,
        min_interval: int = 3,
        rise_hold: int | str = 30,
    ) -> None:
        self.device = device
        self.ceiling = ceiling
        self.device_ttl = device_ttl
        self.options = (rating, ceiling, confirmation_seconds, device_ttl)
        self.policy = dict(
            release_margin=release_margin,
            min_interval=min_interval,
            rise_hold=rise_hold,
        )
        self.watchdog = Watchdog()
        self.planner = VenusPlanner(*self.options, **self.policy)
        self.release_margin = self.planner.release_margin
        self.deadline = self.confirmed_at = None
        self.fallback_state = "idle"
        self.planner.tick(0, ceiling)
        self.record = self.recovery = None

    def tick(
        self,
        now: int,
        incoming: int | None,
        readback: int | None,
        failure: str | None = None,
        *,
        feedback: Feedback | None = None,
        power: float | None = None,
    ) -> Plan:
        self.accepted = None
        plan = self._plan(now, incoming, readback, failure, feedback, power)
        if self.accepted is not None:
            self.deadline = now + ESS_TIMEOUT
            self.confirmed_at = None
            self.fallback_state = "active"
        if self.deadline is None or self.confirmed_at is not None:
            return plan
        # Recovery may restore the ceiling before the planned release. Keep
        # the real verification time even if the link disappears afterwards.
        if readback == self.ceiling and plan.state in ("idle", "fallback", "restored"):
            self.confirmed_at = now
            self.fallback_state = "on-time" if now <= self.deadline else "late"
        elif self.planner is None or self.planner.blocked or not self.planner.online:
            self.fallback_state = "unknown"
        elif now >= self.deadline - self.release_margin:
            self.fallback_state = "pending" if now < self.deadline else "overdue"
        return plan

    def _plan(
        self,
        now: int,
        incoming: int | None,
        readback: int | None,
        failure: str | None,
        feedback: Feedback | None,
        power: float | None,
    ) -> Plan:
        if self.watchdog.tick(now, heartbeat=failure != "hang"):
            self.planner = None
        elif failure == "hang":
            return Plan(None, None, "hang")
        if (failure and failure != "hang") or readback is None:
            self.planner = self.recovery = None
            return Plan(None, None, failure or "offline")
        if self.record is None and (
            type(readback) is not int or readback != self.ceiling
        ):
            # A value without an earlier local intent may belong to another owner.
            self.record = json.dumps({"blocked": True})
            self.planner = self.recovery = None
        if self.planner is None:
            if self.record is not None:
                if self.recovery is None:
                    self.recovery = Recovery(
                        self.record,
                        self.device,
                        self.ceiling,
                        self.options[2],
                        self.device_ttl,
                    )
                plan = self.recovery.tick(now, readback)
                self.record = self.recovery.record
                return plan
            self.recovery = None
            self.watchdog = Watchdog(now)
            self.planner = VenusPlanner(*self.options, **self.policy)
            self.planner.tick(now, readback)
        if incoming is not None:
            self.planner.request(incoming)
        self.accepted = self.planner.pending
        plan = self.planner.tick(now, readback, feedback=feedback, power=power)
        self._save_checkpoint(plan, now, readback)
        return plan

    def _save_checkpoint(self, plan: Plan, now: int, readback: int) -> None:
        if plan.state == "unconfirmed":
            # Preserve the refusal across driver replacement.
            self.record = json.dumps({"blocked": True})
        elif plan.command_watts is not None and plan.command_watts < self.ceiling:
            self.record = Recovery.checkpoint(
                self.device, self.ceiling, plan.command_watts, now, self.device_ttl
            )
        elif plan.command_watts == self.ceiling and self.record is not None:
            # A reboot between fallback and readback must not repeat the release.
            entry = json.loads(self.record)
            entry["released"]["40126"] = now
            self.record = json.dumps(entry)
        elif readback == self.ceiling and (
            plan.state in ("idle", "fallback")
            or (plan.state == "steady" and plan.target_watts == self.ceiling)
        ):
            self.record = None


class SimulatedInverter:
    """Hidden plant shared by the CSV scenarios and the private D-Bus service."""

    visible_at: float
    ramp_start: float
    expires: float | None
    power: float
    available: float

    def __init__(
        self,
        rating: int,
        ceiling: int,
        available: float,
        gradient: float,
        *,
        device_ttl: int = 10,
        retained_limit: bool = False,
        readback_delay: int = 1,
        response_delay: float = 0,
        recovery_gradient: float | None = None,
        ramp_mode: str = "restart",
    ) -> None:
        if not 0 <= available <= rating or not 0 < gradient <= 100:
            raise ValueError("Invalid available power or gradient")
        if recovery_gradient is not None and not 0 < recovery_gradient <= 100:
            raise ValueError("Invalid recovery gradient")
        if ramp_mode not in RAMP_MODES:
            raise ValueError("Invalid response to a superseding cut")
        self.ramp_mode = ramp_mode
        self.available = available
        self.ramp = rating * gradient / 100
        self.recovery_ramp = (
            None if recovery_gradient is None else rating * recovery_gradient / 100
        )
        self.power = min(available, ceiling)
        self.limit = self.visible = self.ceiling = ceiling
        self.visible_at = self.ramp_start = 0
        self.expires = None
        self.device_ttl = device_ttl
        self.retained_limit = retained_limit
        self.readback_delay = readback_delay
        self.response_delay = response_delay

    def observe(self, second: float) -> int:
        # Time passes even when the controller cannot see the device.
        if second == self.expires and not self.retained_limit:
            self.limit = self.visible = self.ceiling
            self.ramp_start = second
        if second >= self.visible_at:
            self.visible = self.limit
        return self.visible

    def dispatch(self, second: float, command: int | None) -> None:
        """Update register state separately from the simulated AC response."""
        if command is not None:
            if self.limit != command:
                # A tighter cap may preserve an already requested descent,
                # including the part of its start delay still outstanding.
                continuing = (
                    self.ramp_mode == "continue" and command < self.limit < self.power
                )
                self.limit = command
                self.visible_at = second + self.readback_delay
                # Calibrated dispatch delay only describes a reduction.
                rising = self.recovery_ramp is not None and command > self.power
                if not continuing:
                    self.ramp_start = second if rising else second + self.response_delay
            self.expires = second + self.device_ttl if self.device_ttl else None

    def advance(self, second: float, command: int | None) -> None:
        self.dispatch(second, command)
        target = min(self.available, self.limit)
        rate = self.ramp
        if self.recovery_ramp is not None and target > self.power:
            rate = self.recovery_ramp
        step = rate * max(0, min(1, second + 1 - self.ramp_start))
        self.power += max(-step, min(step, target - self.power))


class Sample(NamedTuple):
    second: int
    request_watts: int | None
    target_watts: int | None
    command_watts: int | None
    state: str
    ack_elapsed_s: float | None
    readback_watts: int | None
    model_limit_watts: int
    model_power_watts: float
    deadline_second: int | None
    confirmed_second: int | None
    fallback_state: str
    grid_l1_watts: float
    grid_l2_watts: float
    grid_l3_watts: float


def simulate(
    *,
    loads: Sequence[int] = (3000, 4000, 5000),
    regulation: str = "per-phase",
    max_watts: int = 30000,
    ceiling_watts: int | None = None,
    available_watts: int = 12000,
    gradient: float = 0.5,
    scenario: str = "silence",
    ack_delay: float = 0,
    readback_delay: int = 1,
    response_delay: float = 0,
    recovery_gradient: float | None = None,
    ramp_mode: str = "restart",
    confirmation_seconds: int = 3,
    retained_limit: bool = False,
    device_ttl: int = 10,
    release_margin: int | None = None,
    min_interval: int = 3,
) -> Iterator[Sample]:
    """Sample before each command. Readback and physical response can lag."""
    ceiling = max_watts if ceiling_watts is None else ceiling_watts
    supervisor = Supervisor(
        "synthetic-sun2000",
        max_watts,
        ceiling,
        confirmation_seconds,
        device_ttl,
        release_margin=release_margin,
        min_interval=min_interval,
    )
    readback_delay = _readback_delay(readback_delay, response_delay, ack_delay)
    inverter = SimulatedInverter(
        max_watts,
        ceiling,
        available_watts,
        gradient,
        device_ttl=device_ttl,
        retained_limit=retained_limit,
        readback_delay=readback_delay,
        response_delay=response_delay,
        recovery_gradient=recovery_gradient,
        ramp_mode=ramp_mode,
    )
    request, heartbeats, offline = _scenario_schedule(
        scenario, loads, regulation, max_watts, ceiling
    )
    ack_at = hung_planner = None
    for second in range(max(heartbeats) + ESS_TIMEOUT + 10):
        visible = inverter.observe(second)
        if scenario == "conflict" and second == 34:
            visible = min(6500, request - 1) if request else 1
            inverter.limit = inverter.visible = visible
            inverter.expires = None
        power = inverter.power
        online = second not in offline
        incoming = request if second in heartbeats else None
        readback = visible if online else None
        failure = None
        if scenario == "hang" and second == 21:
            hung_planner = supervisor.planner
        if hung_planner is not None and hung_planner is supervisor.planner:
            failure = "hang"
        elif not online:
            failure = "reboot" if scenario == "reboot" else "offline"
        plan = supervisor.tick(second, incoming, readback, failure)
        yield Sample(
            second,
            incoming,
            *plan,
            ack_delay if second == ack_at and online else None,
            readback,
            inverter.limit,
            round(power, 3),
            supervisor.deadline,
            supervisor.confirmed_at,
            supervisor.fallback_state,
            *(round(load - power / 3, 3) for load in loads),
        )
        if plan.command_watts is not None and scenario != "lost-ack":
            ack_at = second + max(1, math.ceil(ack_delay))
        inverter.advance(second, None if scenario == "refusal" else plan.command_watts)


def _readback_delay(
    readback_delay: int, response_delay: float, ack_delay: float
) -> int:
    if not 1 <= readback_delay <= 60 or not 0 <= response_delay <= 60:
        raise ValueError("Invalid readback or response delay")
    if not 0 <= ack_delay <= 60:
        raise ValueError("Invalid acknowledgement delay")
    return max(readback_delay, math.ceil(ack_delay))


def _scenario_schedule(
    scenario: str, loads: Sequence[int], regulation: str, max_watts: int, ceiling: int
) -> tuple[int, set[int], Sequence[int]]:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    request = ess_request(loads, regulation, max_watts)
    if scenario == "conflict" and (request >= ceiling or ceiling < 2):
        raise ValueError("Conflict scenario requires a distinct lower ESS limit")
    heartbeats = {0, 5, 10, 15, 20}
    offline: Sequence[int] = ()
    if scenario in ("disconnect", "reboot", "conflict", "hang"):
        heartbeats.update((25, 40))
        if scenario != "hang":
            offline = range(21, 36)
    elif scenario == "late-disconnect":
        deadline = max(heartbeats) + ESS_TIMEOUT
        offline = range(deadline - 1, deadline + 1)
    return request, heartbeats, offline


def add_control_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--confirmation-seconds", type=int, choices=range(1, 6), default=3
    )
    parser.add_argument(
        "--release-margin",
        type=int,
        choices=range(6),
        help="Seconds reserved for fallback readback (default: confirmation window)",
    )
    parser.add_argument(
        "--min-interval",
        type=int,
        choices=range(1, 6),
        default=3,
        help="Group small reductions over this many seconds (1 disables grouping)",
    )
    parser.add_argument(
        "--device-ttl",
        type=int,
        choices=DEVICE_TIMERS,
        default=10,
        help="Assumed 42019 duration in seconds",
    )
    parser.add_argument(
        "--retained-limit", action="store_true", help="Disable assumed device expiry"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loads", type=int, nargs=3, default=(3000, 4000, 5000))
    parser.add_argument(
        "--regulation", choices=("total", "per-phase"), default="per-phase"
    )
    parser.add_argument("--max-watts", type=int, default=30000)
    parser.add_argument("--ceiling-watts", type=int)
    parser.add_argument("--available-watts", type=int, default=12000)
    parser.add_argument("--gradient", type=float, help="Rated %% per second")
    add_control_options(parser)
    # Distinguish an explicit expiry scenario from the synthetic default.
    parser.set_defaults(device_ttl=None)
    parser.add_argument("--scenario", choices=SCENARIOS, default="silence")
    parser.add_argument("--readback-delay", type=int, help="Seconds")
    parser.add_argument("--ack-delay", type=float, help="Seconds")
    parser.add_argument("--response-delay", type=float, help="Seconds")
    parser.add_argument(
        "--ramp-mode",
        choices=RAMP_MODES,
        default="restart",
        help="Response to a tighter cap during an unfinished reduction",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--trial", type=Path, help="Copied A/B trial, fixed slope")
    source.add_argument("--calibrate", type=Path, help="Fit a copied A/B or T trial")
    parser.add_argument("--leg", choices=("A", "B", "T"))
    parser.add_argument(
        "--nominal-bound",
        choices=("early", "late"),
        help="Explicit delay scenario for an unresolved slope",
    )
    parser.add_argument(
        "--recovery-gradient",
        type=float,
        help="Assumed recovery in rated %%/s when no rise was captured",
    )
    options = _parse_options(parser)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    try:
        samples = simulate(**options)
        first = next(samples)
        writer.writerow(Sample._fields)
        writer.writerow(first)
        writer.writerows(samples)
    except ValueError as exc:
        parser.error(str(exc))


def _parse_options(parser: argparse.ArgumentParser) -> Row:
    args = vars(parser.parse_args())
    trial, leg = args.pop("trial"), args.pop("leg")
    calibration = args.pop("calibrate")
    bound, recovery = args.pop("nominal_bound"), args.pop("recovery_gradient")
    if (trial is None and calibration is None) != (leg is None):
        parser.error("Select one trial source and its --leg together")
    if calibration is None and (bound is not None or recovery is not None):
        parser.error("Use --calibrate for nominal bounds or recovery rates")
    options = {k: v for k, v in args.items() if v is not None}
    profile = note = None
    if calibration is not None:
        assert leg is not None
        profile, note = _calibrated_profile(
            parser, options, calibration, leg, bound, recovery
        )
    if trial is not None:
        from analyze_ess_trial import analyze

        profile = analyze(trial)["profiles"].get(leg)
        if not profile:
            parser.error(
                "No usable profile. Inspect the trial with analyze_ess_trial.py"
            )
    if profile:
        if options["max_watts"] != 30000 or options.keys() & profile.keys():
            parser.error("Use the trial rating, gradient and delays without overrides")
        options.update(profile)
        if note:
            print(note, file=sys.stderr)
    return options


def _calibrated_profile(
    parser: argparse.ArgumentParser,
    options: Row,
    calibration: Path,
    leg: str,
    bound: str | None,
    recovery: float | None,
) -> tuple[Row, str]:
    from calibrate_huawei import simulation_options

    try:
        profile, note, timer = simulation_options(calibration, leg, bound, recovery)
    except ValueError as exc:
        parser.error(str(exc))
    if "device_ttl" not in options:
        options.update(device_ttl=timer, retained_limit=True)
    clock = "retained" if options["retained_limit"] else "assumed expiry"
    note += f" Timer scenario {options['device_ttl']}s, {clock}."
    return profile, note


if __name__ == "__main__":
    main()
