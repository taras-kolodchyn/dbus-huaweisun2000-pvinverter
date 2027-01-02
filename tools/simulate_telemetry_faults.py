"""Synthetic GX faults on the private Modbus pair. No D-Bus or physical I/O."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from quattro_balance import balance  # noqa: E402
from ess_telemetry import Balance, Evidence  # noqa: E402
from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel, Supply  # noqa: E402

CASES = (
    "healthy",
    "frozen-meter",
    "old-l1",
    "old-l2",
    "old-l3",
    "bms-zero",
    "bms-stale",
    "rising-ac",
    "replacement",
    "pv-disagreement",
    "meter-disagreement",
)


def sample(name: str, t: int, power: float, previous: Evidence | None) -> Supply:
    # The synthetic house consumes 6 kW. A further 3 kW may charge the battery.
    charge = 0 if name == "bms-zero" and t >= 8 else 3000
    meter = 6000 + min(charge, max(0, power - 6000)) - power
    e = Evidence(t, (t,) * 3, (meter / 3,) * 3, meter, power, t, charge, 6000)
    if 8 <= t < 14:
        if name == "frozen-meter":
            assert previous is not None
            e = replace(
                e,
                meter_tick=previous.meter_tick,
                meter_w=previous.meter_w,
                phases=previous.phases,
                phase_ticks=previous.phase_ticks,
            )
        elif name.startswith("old-l"):
            phase = int(name[-1]) - 1
            assert previous is not None
            stamps = [t] * 3
            values = list(e.phases)
            stamps[phase] = previous.phase_ticks[phase]
            values[phase] = previous.phases[phase]
            e = replace(e, phase_ticks=tuple(stamps), phases=tuple(values))
        elif name == "bms-stale":
            e = replace(e, bms_tick=7)
        elif name == "pv-disagreement":
            e = replace(e, pv_estimate_w=power + 1000)
        elif name == "meter-disagreement":
            e = replace(e, meter_w=meter + 1000)
    return Supply(t, 1, 1, True, grid_w=9000, evidence=e)


BALANCE_CASES = (
    "healthy",
    "fresh-frozen",
    "phase-swap",
    "stale-mppt",
    "battery-drift",
    "ve-and-meter",
)


def balance_sample(
    name: str, t: int, power: float, previous: Evidence | None, position: int, mode: int
) -> Supply:
    # Three independent load phases. Keep the converter demand fixed across
    # a load drop so the upstream grid reading must change at second eight.
    loads = (1500, 3000, 5500 if t < 8 else 2500)
    pv_out = power / 3 if position == 1 else 0
    targets = tuple(w - pv_out - ac for w, ac in zip(loads, (900, -600, 300)))
    flow = balance(mode, position, loads, power, targets, charge=4000, mppt=2400)
    cross = Balance(
        position, t, t, (t, t), flow.active_in, flow.output, flow.battery, (1100, 1300)
    )
    phases = flow.grid
    if 8 <= t < 14:
        if name == "fresh-frozen":
            assert previous is not None
            phases = previous.phases
        elif name == "phase-swap":
            phases = (phases[1], phases[0], phases[2])
        elif name == "stale-mppt":
            cross = replace(cross, mppt_ticks=(7, t))
        elif name == "battery-drift":
            cross = replace(cross, battery_w=flow.battery - 500)
        elif name == "ve-and-meter":
            phases = tuple(w + 200 for w in phases)
            cross = replace(cross, active_in=tuple(w + 200 for w in flow.active_in))
    e = Evidence(
        t,
        (t,) * 3,
        phases,
        sum(phases),
        power,
        t,
        4000,
        sum(loads),
        flow.mppt,
        flow.mppt,
    )
    return Supply(t, 1, 1, True, grid_w=9000, evidence=e, balance=cross)


def run(
    name: str, gradient: float = 5, *, position: int | None = None, mode: int = 1
) -> Row:
    if name not in (BALANCE_CASES if position is not None else CASES):
        raise ValueError("Unknown scenario")
    m = PowerLimitModel(
        ModelConfig(
            plant=PlantConfig(gradient=gradient, device_ttl=90),
            policy=RecoveryPolicy.checked(check_balance=position is not None),
        )
    )
    rows = []
    previous = None

    def observe(t: int, power: float, available: float) -> Supply:
        nonlocal previous
        if position is None:
            supply = sample(name, t, power, previous)
        else:
            supply = balance_sample(name, t, power, previous, position, mode)
        previous = supply.evidence
        return supply

    with m.loopback() as d:
        for t in range(36):
            if name == "replacement":
                if t == 8:
                    d.inject("dongle-restart", 2)
                if t == 10:
                    d.inject("replace-device", 42)
            if name == "rising-ac" and 8 <= t <= 10:
                d.inject("ac-output", 9500 + 500 * (t - 8))
            if t % 5 == 1:
                m.request(9000)
            m.step(sample_site=observe)
            p = m.paths
            rows.append(
                dict(
                    t=t,
                    evidence=p[DIAG + "Evidence"],
                    state=p[DIAG + "State"],
                    command_w=p[DIAG + "CommandWatts"],
                    limit_w=p[DIAG + "ReadbackWatts"],
                    power_w=m.pv["/Ac/Power"] if m.pv else None,
                )
            )
        return dict(
            **(dict(position=position, mode=mode) if position is not None else {}),
            scenario=name,
            gradient=gradient,
            accepted=d.snapshot()["accepted"],
            rows=rows,
        )


def balance_matrix() -> list[Row]:
    return [
        run(name, g, position=p, mode=m)
        for name in BALANCE_CASES
        for g in (0.5, 5)
        for p in (1, 2)
        for m in (1, 2)
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--balance",
        action="store_true",
        help="Cross-check independent AC and DC measurements",
    )
    if parser.parse_args().balance:
        rows = balance_matrix()
    else:
        rows = [run(name, g) for name in CASES for g in (0.5, 5)]
    print(json.dumps(rows, indent=2))
