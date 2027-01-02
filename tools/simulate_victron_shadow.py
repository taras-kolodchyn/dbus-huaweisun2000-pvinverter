"""Synthetic GX source changes, with no D-Bus, Modbus or device dependencies."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dbus_huaweisun2000_pvinverter.power_shadow import (  # noqa: E402
    PowerShadow,
    pv_problem,
)
from dbus_huaweisun2000_pvinverter.victron_shadow import (  # noqa: E402
    VictronShadow as VictronShadow,
)


def gx_sample(**changes: Any) -> Row:
    """Illustrative three-phase site, generator on AC-In 1, grid on AC-In 2."""
    row = dict(
        Hub=4,
        EssAssistant=5,
        Source=1,
        ActiveInput=1,
        AcInput1=2,
        AcInput2=1,
        VebusConnected=1,
        Phases=3,
        BmsControl=1,
        BatteryConnected=1,
        Voltage=50,
        Soc=89,
        ChargeCurrentLimit=320,
        VebusChargeCurrentLimit=260,
        BatteryPower=3000,
        Hub4Mode=1,
        BatteryLifeState=2,
        GridSetpoint=50,
        DynamicEssActive=1,
        DynamicEssError=0,
    )
    for i in (1, 2):
        prefix = f"Mppt{i}/"
        row[prefix + "Instance"] = 278 + i
        row[prefix + "Connected"] = 1
        row[prefix + "Voltage"] = 50
        row[prefix + "Current"] = 20 * i
    for i in (1, 2, 3):
        row[f"L{i}/OutputPower"] = -3000
        row[f"L{i}/InputPower"] = -1000
    row.update(changes)
    return row


def scenario(position: int) -> Iterator[Row]:
    meter_model = PowerShadow()
    model = VictronShadow()
    pv = {
        "/Ac/Power": 12000,
        "/Ac/MaxPower": 30000,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
    }
    meter = {
        "State": "online",
        "Type": 1,
        "Power": 3000,
        **{f"L{i}/Power": 1000 for i in (1, 2, 3)},
    }
    grid = gx_sample()
    island = gx_sample(Source=240, ActiveInput=240)
    full = dict(island, Soc=100, ChargeCurrentLimit=0, BatteryPower=0)
    gen = gx_sample(Source=2, ActiveInput=0)
    events = [
        (0, grid, "online"),
        (6, grid, "online"),
        (12, grid, "read-error"),
        (18, island, "read-error"),
        (24, island, "read-error"),
        (30, full, "read-error"),
        (36, gen, "read-error"),
        (42, grid, "online"),
        (48, grid, "online"),
        (61, grid, "silence"),
        (66, grid, "online"),
        (72, grid, "online"),
    ]
    for offset, gx, state in events:
        t = 100 + offset
        if state != "silence":
            pair = meter_model.update(
                pv, t, dict(meter, State=state, LastUpdateTimestamp=t), t
            )
            model.observe(t, pv, pv_problem(pv, t, t), pair)
        yield dict(Seconds=offset, **model.evaluate(t, (t, gx), position))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--position",
        type=int,
        choices=(0, 1, 2),
        default=1,
        help="0 = AC-In 1, 1 = AC-Out (default), 2 = AC-In 2",
    )
    writer = csv.DictWriter(
        sys.stdout,
        (
            "Seconds",
            "Mode",
            "State",
            "Reason",
            "MeterState",
            "Watchdog",
            "ChargeBudget",
            "Backfeed",
            "Target",
            "Limit",
        ),
        extrasaction="ignore",
    )
    writer.writeheader()
    writer.writerows(scenario(parser.parse_args().position))
