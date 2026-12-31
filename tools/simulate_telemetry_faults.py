"""Synthetic GX faults on the private Modbus pair. No D-Bus or physical I/O."""

import json
from dataclasses import replace
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_telemetry import Evidence  # noqa: E402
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


def sample(name, t, power, previous):
    # The synthetic house consumes 6 kW. A further 3 kW may charge the battery.
    charge = 0 if name == "bms-zero" and t >= 8 else 3000
    meter = 6000 + min(charge, max(0, power - 6000)) - power
    e = Evidence(t, (t,) * 3, (meter / 3,) * 3, meter, power, t, charge, 6000)
    if 8 <= t < 14:
        if name == "frozen-meter":
            e = replace(
                e,
                meter_tick=previous.meter_tick,
                meter_w=previous.meter_w,
                phases=previous.phases,
                phase_ticks=previous.phase_ticks,
            )
        elif name.startswith("old-l"):
            phase = int(name[-1]) - 1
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


def run(name, gradient=5):
    if name not in CASES:
        raise ValueError("Unknown scenario")
    m = PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        device_ttl=90,
        gradient=gradient,
    )
    rows = []
    previous = None

    def observe(t, power, available):
        nonlocal previous
        supply = sample(name, t, power, previous)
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
            scenario=name,
            gradient=gradient,
            accepted=d.snapshot()["accepted"],
            rows=rows,
        )


if __name__ == "__main__":
    print(json.dumps([run(name, g) for name in CASES for g in (0.5, 5)], indent=2))
