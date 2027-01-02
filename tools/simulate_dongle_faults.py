"""Exercise the synthetic source controller through paired loopback Modbus TCP."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel, Supply  # noqa: E402
from simulate_venus_ess import DEVICE_TIMERS  # noqa: E402


@dataclass(frozen=True)
class Scenario:
    events: tuple[tuple[int, str, int], ...] = ()
    write_fault: str | None = None
    renewal_fault: str | None = None
    delay: int = 1
    retained: bool = False
    stale: bool = False
    generator: bool = False


FLAPPING = tuple((t, "outage", 2) for t in range(12, 192, 5))
CASES = {
    "healthy": Scenario(),
    "lost-ack": Scenario(write_fault="lost-ack", delay=3),
    "lost-ack-outage": Scenario(((2, "outage", 5),), write_fault="lost-ack"),
    "refused": Scenario(write_fault="refuse"),
    "lost-renewal": Scenario(renewal_fault="lost-ack"),
    "refused-renewal": Scenario(renewal_fault="refuse"),
    "late-readback": Scenario(delay=4),
    "no-ac-response": Scenario(((1, "freeze-ac", 210),)),
    "partial-stall": Scenario(((2, "freeze-ac", 210),)),
    "delayed-ac": Scenario(((1, "freeze-ac", 10),)),
    "partial-read": Scenario(((8, "missing-limit", 5),)),
    "external-cut": Scenario(((8, "external-limit", 4000),)),
    "external-rise": Scenario(((8, "external-limit", 11000),)),
    "external-offline": Scenario(((8, "outage", 6), (10, "external-limit", 4000))),
    "dongle-restart": Scenario(((8, "dongle-restart", 5),)),
    "inverter-restart": Scenario(((8, "inverter-restart", 5),)),
    "inverter-retained": Scenario(((8, "inverter-restart", 5),), retained=True),
    "timer-offline": Scenario(((8, "outage", 86),)),
    "flapping": Scenario(FLAPPING),
    "flapping-stalled": Scenario(((1, "freeze-ac", 210), *FLAPPING)),
    "stale-gx": Scenario(stale=True),
    "generator-outage": Scenario(((8, "outage", 5),), generator=True),
}


def simulate(
    name: str,
    *,
    gradient: float = 0.5,
    ttl: int = 90,
    guarded: bool = True,
    trace: bool = False,
) -> Row:
    case = CASES[name]
    model = PowerLimitModel(
        ModelConfig(
            plant=PlantConfig(
                gradient=gradient,
                retained_limit=case.retained,
                device_ttl=ttl,
                readback_delay=case.delay,
            ),
            policy=RecoveryPolicy(source_policy=True, dongle_guard=guarded),
        )
    )
    rows = []
    with model.loopback() as dongle:
        if case.write_fault:
            dongle.fail_next_write(case.write_fault)
        for t in range(210):
            if t == 2 and case.renewal_fault:
                dongle.fail_next_write(case.renewal_fault)
            for at, event, value in case.events:
                if at == t:
                    dongle.inject(event, value)
            supply = Supply(t, 1, 1, True, grid_w=9000)
            if case.stale and 8 <= t < 30:
                supply = Supply(7, 1, 1, True, grid_w=9000)
            if case.generator and t >= 10:
                supply = Supply(t, 2, 0, True)
            # Only FC03 and the timestamped GX snapshot enter the controller.
            # Hidden plant state below is sampled at the same instant for audit.
            truth = dongle.snapshot()
            if t % 5 == 1:
                model.request(9000)
            model.step(supply=supply)
            p = model.paths
            rows.append(
                dict(
                    t=t,
                    source=p[DIAG + "Supply"],
                    state=p[DIAG + "State"],
                    result=p[DIAG + "Result"],
                    command_w=p[DIAG + "CommandWatts"],
                    readback_w=p[DIAG + "ReadbackWatts"],
                    ac_w=model.pv["/Ac/Power"] if model.pv else None,
                    device_w=truth["limit_w"],
                    device_ac_w=truth["power_w"],
                )
            )
        accepted = dongle.snapshot()["accepted"]
    commands = [r for r in rows if r["command_w"] is not None]
    blocked = ("ac-stalled", "conflict", "write-refused", "unknown-renewal")
    block = next((r for r in rows if r["state"] in blocked), None)
    summary = dict(
        scenario=name,
        gradient=gradient,
        ttl_s=ttl,
        guarded=guarded,
        attempts=len(commands),
        accepted=accepted,
        renewals=sum(r["command_w"] == r["readback_w"] for r in commands),
        offline_s=sum(r["result"] == "offline" for r in rows),
        block_s=block["t"] if block else None,
        reason=block["state"] if block else None,
        final_limit_w=rows[-1]["device_w"],
        final_ac_w=rows[-1]["device_ac_w"],
    )
    if trace:
        summary["trace"] = rows
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=CASES)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5))
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS, default=90)
    parser.add_argument(
        "--compare", action="store_true", help="Also run the original source policy"
    )
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    results = [
        simulate(name, gradient=g, ttl=args.device_ttl, guarded=guard, trace=args.trace)
        for name in ([args.scenario] if args.scenario else CASES)
        for g in ([args.gradient] if args.gradient else (0.5, 5))
        for guard in ((False, True) if args.compare else (True,))
    ]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
