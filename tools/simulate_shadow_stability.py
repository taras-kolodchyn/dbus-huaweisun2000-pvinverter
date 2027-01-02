"""Synthetic load steps for the offline Shadow Mode controller and PV model."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence
    from shadow_dynamics import Dynamics
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))

from replay_victron_shadow import (  # noqa: E402
    DEVICE_TIMERS,
    add_dynamics_options,
    dynamics_options,
    replay,
)
from simulate_victron_shadow import gx_sample  # noqa: E402

SCENARIOS = ("heat-pump", "clouds", "imbalance", "dual-mppt")


def site(scenario: str, second: int) -> tuple[int, tuple[int, ...], tuple[int, int]]:
    """Return available PV, gross phase consumption and two DC charger currents."""
    if scenario == "heat-pump":
        # A 9 kW balanced load stops and restarts before the slow ramp settles.
        pump = 0 if 15 <= second % 65 < 35 else 3000
        return 13800, (1500 + pump, 1800 + pump, 1600 + pump), (0, 0)
    if scenario == "clouds":
        pv = (13500, 7200, 2100, 6300, 12000, 14000, 9900, 5400)
        return pv[second // 10 % len(pv)], (2500, 3600, 3200), (0, 0)
    if scenario == "imbalance":
        # Repeated 25 W excursions on the lightest phase change its cap by 75 W.
        return 13200, (1425 if second % 50 >= 10 else 1400, 4200, 6400), (0, 0)
    if scenario == "dual-mppt":
        currents = ((8, 12), (34, 46), (20, 30), (10, 8))
        return 12000, (2700, 3200, 3000), currents[second // 40 % 4]
    raise ValueError("Unknown site scenario")


def records(scenario: str, seconds: int = 300) -> Iterator[Row]:
    """Grid on AC-In 2, 30 kW PV on AC-Out, 5 s meter and 2 s GX polling."""
    for second in range(seconds):
        now = 1000 + second
        generation, _, _ = site(scenario, second)
        if second % 5 == 0:
            paired, loads, currents = site(scenario, second)
            # In the DC solar case assume 5 kW of battery charging shared
            # between both chargers and AC. The battery budget is 5 kW.
            charge = 5000 - 50 * sum(currents) if scenario == "dual-mppt" else 0
            flows = [load + (charge - paired) / 3 for load in loads]
            pair = dict(
                State="active",
                Generation=paired,
                MaxPower=30000,
                DeviceStatus=512,
                LastUpdateTimestamp=now,
                GridPower=sum(flows),
            )
            pair.update({f"L{i}/GridPower": w for i, w in enumerate(flows, 1)})
        if second % 2 == 0:
            _, loads, currents = site(scenario, second)
            dc = scenario == "dual-mppt"
            gx = gx_sample(
                Soc=85 if dc else 100,
                BatteryPower=5000 if dc else 0,
                ChargeCurrentLimit=100 if dc else 0,
                LastUpdateTimestamp=now,
                Position=1,
                State="grid",
            )
            for i, a in enumerate(currents, 1):
                gx[f"Mppt{i}/Current"] = a
            for i, load in enumerate(loads, 1):
                gx[f"L{i}/OutputPower"] = load - generation / 3
                gx[f"L{i}/InputPower"] = (
                    load
                    - generation / 3
                    + ((5000 - 50 * sum(currents)) / 3 if dc else 0)
                )
        yield dict(
            version=1,
            timestamp=now,
            pv={
                "Connected": 1,
                "Ac/Power": generation,
                "Ac/MaxPower": 30000,
                "Ac/NumberOfPhases": 3,
                "Diagnostics/DeviceStatus": 512,
                "Diagnostics/LastUpdateTimestamp": now,
            },
            shadow={**pair, **{"Victron/" + k: v for k, v in gx.items()}},
        )


def compare(
    config: Dynamics, ttl: int, scenarios: Sequence[str] = SCENARIOS
) -> Iterator[Row]:
    for scenario in scenarios:
        result = replay(map(json.dumps, records(scenario)), ttl=ttl, dynamics=config)
        for mode, runs in result["dynamics"]["grid"].items():
            for case in runs:
                yield dict(scenario=scenario, mode=mode, **case)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS)
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS, default=10)
    add_dynamics_options(parser)
    args = parser.parse_args()
    try:
        cases = compare(
            dynamics_options(args),
            args.device_ttl,
            [args.scenario] if args.scenario else SCENARIOS,
        )
        first = next(cases)
        writer = csv.DictWriter(sys.stdout, fieldnames=list(first))
        writer.writeheader()
        writer.writerow(first)
        writer.writerows(cases)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
