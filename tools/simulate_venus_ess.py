"""Offline Venus OS 3.90 ESS scenarios. All inputs and feedback are synthetic."""

import argparse
import csv
import json
import math
from pathlib import Path
import sys
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402

ESS_TIMEOUT = 60
DEVICE_TTL = 10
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


def ess_request(loads, regulation, max_watts):
    """Illustrate a full battery, no other source and symmetric three-phase PV."""
    if len(loads) != 3 or any(type(w) is not int or w < 0 for w in loads):
        raise ValueError("Expected three non-negative whole-watt loads")
    if regulation == "per-phase":
        return min(max_watts, 3 * min(loads))
    if regulation == "total":
        return min(max_watts, sum(loads))
    raise ValueError("Unknown regulation mode")


class Plan(NamedTuple):
    target_watts: int | None
    command_watts: int | None
    state: str


class VenusPlanner:
    """Plan one total power limit, with feedback at one-second intervals.

    An old readback can persist briefly. An unrelated value or a confirmation
    timeout blocks new commands for the rest of the run.
    """

    def __init__(self, max_watts, ceiling_watts, confirmation_seconds=3):
        if type(max_watts) is not int or max_watts <= 0:
            raise ValueError("Expected a positive integer rating")
        if type(ceiling_watts) is not int or not 0 <= ceiling_watts <= max_watts:
            raise ValueError("Expected an integer ceiling within the rating")
        if not 1 <= confirmation_seconds <= DEVICE_TTL // 2:
            raise ValueError("Confirmation window must be 1 to 5 seconds")
        self.max_watts = max_watts
        self.ceiling = ceiling_watts
        self.limiter = None
        self.last_command = None
        self.confirmation_seconds = confirmation_seconds
        self.previous = None
        self.renew_until = None
        self.pending = None
        self.blocked = False
        self.online = False

    def request(self, watts):
        """Accept every valid SetValue, even when equal to the last readback."""
        if (
            self.blocked
            or not self.online
            or type(watts) not in (int, float)
            or not 0 <= watts <= self.max_watts
        ):
            return False
        self.pending = watts
        return True

    def tick(self, now, readback_watts):
        request_watts, self.pending = self.pending, None
        self.online = (
            type(readback_watts) is int and 0 <= readback_watts <= self.max_watts
        )
        if not self.online:
            self.limiter = self.last_command = self.renew_until = None
            self.previous = None
            return Plan(None, None, "offline")
        waiting = False
        if self.last_command and readback_watts != self.last_command[1]:
            age = now - self.last_command[0]
            if readback_watts == self.previous and age < self.confirmation_seconds:
                waiting = True
            elif age >= DEVICE_TTL and readback_watts == self.ceiling:
                self.last_command = None
            else:
                self.blocked = True
        else:
            self.previous = None
        if self.blocked:
            return Plan(None, None, "unconfirmed")

        if self.limiter is None:
            if waiting:
                return Plan(self.last_command[1], None, "confirming")
            if request_watts is None:
                return Plan(None, None, "idle")
            self.limiter = PowerLimiter(
                self.max_watts, ceiling_watts=self.ceiling, timeout_seconds=ESS_TIMEOUT
            )

        decision = self.limiter.update(now, request_watts)
        if request_watts is not None:
            # Even if the link fails just before ESS expiry, the last lease
            # must not outlive the ESS request in the assumed TTL model.
            self.renew_until = now + ESS_TIMEOUT - DEVICE_TTL
        target = decision.limit_watts
        if waiting:
            return Plan(target, None, "confirming")
        state = decision.reason
        command = None
        if now > self.renew_until and readback_watts < target < self.ceiling:
            # A second queued rise can mature too late for a full device TTL.
            return Plan(readback_watts, None, "hold")
        if target != readback_watts:
            command = target
        elif target < self.ceiling and now <= self.renew_until:
            if (
                self.last_command is None
                or now - self.last_command[0] >= DEVICE_TTL // 2
                or now == self.renew_until
            ):
                command = target
                state = "renew"
        if command is not None:
            self.last_command = (now, command)
            self.previous = readback_watts if command != readback_watts else None
        if decision.reason == "fallback":
            self.limiter = None
        return Plan(target, command, state)


class Recovery:
    """Simulate a supervisor with a JSON record independent of driver memory.

    Time here is the simulation clock, which survives the simulated reboot.
    Only a known, still-owned watt limit can be released. No register I/O.
    """

    def __init__(self, record, device, ceiling, confirmation_seconds=3):
        self.record = record
        self.ceiling = ceiling
        self.grace = confirmation_seconds
        self.last_sample = None
        self.blocked = False
        try:
            entry = json.loads(record)
            release = entry["release"]
            self.blocked = not (
                entry["device"] == device
                and type(entry["original"]) is int
                and entry["original"] == ceiling
                and type(entry["limit"]) is int
                and 0 <= entry["limit"] < ceiling
                and type(entry["sent"]) is int
                and (release is None or type(release) is int)
            )
            self.entry = entry
        except (KeyError, TypeError, ValueError):
            self.blocked = True

    @staticmethod
    def checkpoint(device, ceiling, limit, now):
        return json.dumps(
            dict(device=device, original=ceiling, limit=limit, sent=now, release=None)
        )

    def tick(self, now, observed):
        if observed is None:
            self.last_sample = None
            return Plan(None, None, "offline")
        if self.blocked:
            return Plan(None, None, "conflict")
        entry = self.entry
        owned, release = entry["limit"], entry["release"]
        age = now - entry["sent"]
        if (
            not 0 <= age <= ESS_TIMEOUT
            or (release is not None and not entry["sent"] <= release <= now)
            or type(observed) is not int
            or observed not in (owned, self.ceiling)
        ):
            self.blocked = True
            return Plan(None, None, "conflict")

        consecutive = self.last_sample == (now - 1, observed)
        self.last_sample = (now, observed)
        if age < self.grace:
            return Plan(None, None, "checking")
        if observed == self.ceiling and consecutive:
            self.record = None
            return Plan(None, None, "restored")
        if release is not None:
            state = "restore-unverified" if now - release >= 5 else "restoring"
            return Plan(None, None, state)
        if observed == owned and consecutive:
            # Record the one attempt before emitting it. A second restart
            # must only recheck the result, never replay a release.
            entry["release"] = now
            self.record = json.dumps(entry)
            return Plan(self.ceiling, self.ceiling, "restore")
        return Plan(None, None, "checking")


class Supervisor:
    """Keep the model journal separate from the replaceable ESS planner."""

    def __init__(self, device, rating, ceiling, confirmation_seconds):
        self.device = device
        self.ceiling = ceiling
        self.options = (rating, ceiling, confirmation_seconds)
        self.planner = VenusPlanner(*self.options)
        self.planner.tick(0, ceiling)
        self.record = self.recovery = None

    def tick(self, now, incoming, readback, failure=None):
        if failure:
            self.planner = self.recovery = None
            return Plan(None, None, failure)
        if self.planner is None:
            if self.record is not None:
                if self.recovery is None:
                    self.recovery = Recovery(
                        self.record, self.device, self.ceiling, self.options[2]
                    )
                plan = self.recovery.tick(now, readback)
                self.record = self.recovery.record
                return plan
            self.planner = VenusPlanner(*self.options)
            self.planner.tick(now, readback)
        if incoming is not None:
            self.planner.request(incoming)
        plan = self.planner.tick(now, readback)
        if plan.state == "unconfirmed":
            # Preserve the refusal across driver replacement.
            self.record = json.dumps({"blocked": True})
        elif plan.command_watts is not None and plan.command_watts < self.ceiling:
            self.record = Recovery.checkpoint(
                self.device, self.ceiling, plan.command_watts, now
            )
        elif readback == self.ceiling and plan.state in ("idle", "fallback"):
            self.record = None
        return plan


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
    grid_l1_watts: float
    grid_l2_watts: float
    grid_l3_watts: float


def simulate(
    *,
    loads=(3000, 4000, 5000),
    regulation="per-phase",
    max_watts=30000,
    ceiling_watts=None,
    available_watts=12000,
    gradient=0.5,
    scenario="silence",
    ack_delay=0,
    readback_delay=1,
    response_delay=0,
    confirmation_seconds=3,
    retained_limit=False,
):
    """Sample before each command. Readback and physical response can lag."""
    ceiling = max_watts if ceiling_watts is None else ceiling_watts
    supervisor = Supervisor(
        "synthetic-sun2000", max_watts, ceiling, confirmation_seconds
    )
    if not 1 <= readback_delay <= 60 or not 0 <= response_delay <= 60:
        raise ValueError("Invalid readback or response delay")
    if not 0 <= ack_delay <= 60:
        raise ValueError("Invalid acknowledgement delay")
    readback_delay = max(readback_delay, math.ceil(ack_delay))
    if not 0 <= available_watts <= max_watts or not 0 < gradient <= 100:
        raise ValueError("Invalid available power or gradient")
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    request = ess_request(loads, regulation, max_watts)
    if scenario == "conflict" and (request >= ceiling or ceiling < 2):
        raise ValueError("Conflict scenario requires a distinct lower ESS limit")
    heartbeats = {0, 5, 10, 15, 20}
    offline = ()
    if scenario in ("disconnect", "reboot", "conflict", "hang"):
        heartbeats.update((25, 40))
        offline = range(21, 24 if scenario == "hang" else 36)
    elif scenario == "late-disconnect":
        deadline = max(heartbeats) + ESS_TIMEOUT
        offline = range(deadline - 1, deadline + 1)
    ramp = max_watts * gradient / 100
    power = min(available_watts, ceiling)
    limit = visible = ceiling
    visible_at = ramp_start = 0
    expires = None
    ack_at = None
    for second in range(max(heartbeats) + ESS_TIMEOUT + 10):
        # Hidden plant state continues to evolve even with the link down.
        if second == expires and not retained_limit:
            limit = visible = ceiling
            ramp_start = second
        if scenario == "conflict" and second == 34:
            limit = visible = min(6500, request - 1) if request else 1
            expires = None
        if second >= visible_at:
            visible = limit
        online = second not in offline
        incoming = request if second in heartbeats else None
        readback = visible if online else None
        failure = None
        if not online:
            failure = scenario if scenario in ("hang", "reboot") else "offline"
        plan = supervisor.tick(second, incoming, readback, failure)
        yield Sample(
            second,
            incoming,
            *plan,
            ack_delay if second == ack_at and online else None,
            readback,
            limit,
            round(power, 3),
            *(round(load - power / 3, 3) for load in loads),
        )
        if plan.command_watts is not None and scenario != "lost-ack":
            ack_at = second + max(1, math.ceil(ack_delay))
        if plan.command_watts is not None and scenario != "refusal":
            if limit != plan.command_watts:
                limit = plan.command_watts
                visible_at = second + readback_delay
                ramp_start = second + response_delay
            expires = second + DEVICE_TTL
        target = min(available_watts, limit)
        step = ramp * max(0, min(1, second + 1 - ramp_start))
        power += max(-step, min(step, target - power))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loads", type=int, nargs=3, default=(3000, 4000, 5000))
    parser.add_argument(
        "--regulation", choices=("total", "per-phase"), default="per-phase"
    )
    parser.add_argument("--max-watts", type=int, default=30000)
    parser.add_argument("--ceiling-watts", type=int)
    parser.add_argument("--available-watts", type=int, default=12000)
    parser.add_argument("--gradient", type=float, help="Rated %% per second")
    parser.add_argument("--scenario", choices=SCENARIOS, default="silence")
    parser.add_argument(
        "--retained-limit", action="store_true", help="Disable assumed device expiry"
    )
    parser.add_argument("--readback-delay", type=int, help="Seconds")
    parser.add_argument("--ack-delay", type=float, help="Seconds")
    parser.add_argument("--response-delay", type=float, help="Seconds")
    parser.add_argument("--confirmation-seconds", type=int, default=3)
    parser.add_argument("--trial", type=Path, help="Copied A/B trial directory")
    parser.add_argument("--leg", choices=("A", "B"))
    args = vars(parser.parse_args())
    trial, leg = args.pop("trial"), args.pop("leg")
    if (trial is None) != (leg is None):
        parser.error("Use --trial and --leg together")
    options = {k: v for k, v in args.items() if v is not None}
    if trial is not None:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from analyze_ess_trial import analyze

        profile = analyze(trial)["profiles"].get(leg)
        if not profile:
            parser.error(
                "No usable profile. Inspect the trial with analyze_ess_trial.py"
            )
        if options["max_watts"] != 30000 or options.keys() & profile.keys():
            parser.error("Use the trial rating, gradient and delays without overrides")
        options.update(profile)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    try:
        samples = simulate(**options)
        first = next(samples)
        writer.writerow(Sample._fields)
        writer.writerow(first)
        writer.writerows(samples)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
