"""Offline Venus OS 3.90 ESS scenarios with optional local plant calibration."""

from __future__ import annotations

import argparse
import csv
import math
import sys
from pathlib import Path
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ess_watchdog import (  # noqa: E402
    ESS_TIMEOUT,
    DEVICE_TIMERS,
    Plan,
    Recovery,
    Watchdog,
    validate_timer,
)
from ess_inverter import (  # noqa: E402
    SimulatedInverter,
    RAMP_MODES,
)
from ess_planner import (  # noqa: E402
    VenusPlanner,
    Supervisor,
)

__all__ = [
    "ESS_TIMEOUT",
    "DEVICE_TIMERS",
    "Plan",
    "Recovery",
    "Watchdog",
    "validate_timer",
    "SimulatedInverter",
    "RAMP_MODES",
    "VenusPlanner",
    "Supervisor",
    "simulate",
    "add_control_options",
    "ess_request",
]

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


def ess_request(loads: Sequence[int], regulation: str, max_watts: int) -> int:
    """Illustrate a full battery, no other source and symmetric three-phase PV."""
    if len(loads) != 3 or any(type(w) is not int or w < 0 for w in loads):
        raise ValueError("Expected three non-negative whole-watt loads")
    if regulation == "per-phase":
        return min(max_watts, 3 * min(loads))
    if regulation == "total":
        return min(max_watts, sum(loads))
    raise ValueError("Unknown regulation mode")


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
