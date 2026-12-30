"""Offline Venus OS 3.90 ESS scenarios. All inputs and feedback are synthetic."""

import argparse
import csv
from pathlib import Path
import sys
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402

ESS_TIMEOUT = 60
DEVICE_TTL = 10
SCENARIOS = ("silence", "disconnect", "late-disconnect", "refusal")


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

    Disconnection discards the request. A command that is not confirmed on the
    following tick blocks further commands for the rest of this simulation.
    """

    def __init__(self, max_watts, ceiling_watts):
        if type(max_watts) is not int or max_watts <= 0:
            raise ValueError("Expected a positive integer rating")
        if type(ceiling_watts) is not int or not 0 <= ceiling_watts <= max_watts:
            raise ValueError("Expected an integer ceiling within the rating")
        self.max_watts = max_watts
        self.ceiling = ceiling_watts
        self.limiter = None
        self.last_command = None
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
            return Plan(None, None, "offline")
        if self.last_command and readback_watts != self.last_command[1]:
            expired = now >= self.last_command[0] + DEVICE_TTL
            if expired and readback_watts == self.ceiling:
                self.last_command = None
            else:
                self.blocked = True
        if self.blocked:
            return Plan(None, None, "unconfirmed")

        if self.limiter is None:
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
        if decision.reason == "fallback":
            self.limiter = None
        return Plan(target, command, state)


class Sample(NamedTuple):
    second: int
    request_watts: int | None
    target_watts: int | None
    command_watts: int | None
    state: str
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
):
    """Sample before each command. The first new readback is one tick later."""
    ceiling = max_watts if ceiling_watts is None else ceiling_watts
    planner = VenusPlanner(max_watts, ceiling)
    if not 0 <= available_watts <= max_watts or not 0 < gradient <= 100:
        raise ValueError("Invalid available power or gradient")
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    request = ess_request(loads, regulation, max_watts)
    heartbeats = {0, 5, 10, 15, 20}
    offline = ()
    if scenario == "disconnect":
        heartbeats.update((25, 40))
        offline = range(21, 36)
    elif scenario == "late-disconnect":
        deadline = max(heartbeats) + ESS_TIMEOUT
        offline = range(deadline - 1, deadline + 1)
    ramp = max_watts * gradient / 100
    power = min(available_watts, ceiling)
    limit = ceiling
    expires = None
    planner.tick(0, limit)  # Initial feedback before accepting ESS requests.
    for second in range(max(heartbeats) + ESS_TIMEOUT + 2):
        # Hidden plant state continues to evolve even with the link down.
        if second == expires:
            limit = ceiling
        online = second not in offline
        incoming = request if second in heartbeats else None
        if incoming is not None:
            planner.request(incoming)
        readback = limit if online else None
        plan = planner.tick(second, readback)
        yield Sample(
            second,
            incoming,
            *plan,
            readback,
            limit,
            round(power, 3),
            *(round(load - power / 3, 3) for load in loads),
        )
        if plan.command_watts is not None and scenario != "refusal":
            limit = plan.command_watts
            expires = second + DEVICE_TTL
        target = min(available_watts, limit)
        power += max(-ramp, min(ramp, target - power))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loads", type=int, nargs=3, default=(3000, 4000, 5000))
    parser.add_argument(
        "--regulation", choices=("total", "per-phase"), default="per-phase"
    )
    parser.add_argument("--max-watts", type=int, default=30000)
    parser.add_argument("--ceiling-watts", type=int)
    parser.add_argument("--available-watts", type=int, default=12000)
    parser.add_argument(
        "--gradient", type=float, default=0.5, help="Rated %% per second"
    )
    parser.add_argument("--scenario", choices=SCENARIOS, default="silence")
    args = parser.parse_args()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    try:
        samples = simulate(**vars(args))
        first = next(samples)
        writer.writerow(Sample._fields)
        writer.writerow(first)
        writer.writerows(samples)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
