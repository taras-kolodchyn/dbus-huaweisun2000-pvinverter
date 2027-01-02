"""Source-specific Shadow Mode calculations without clocks, I/O or hold state."""

from dataclasses import dataclass

from .samples import (
    Amperes,
    BatterySnapshot,
    Fields,
    GridPair,
    GridSnapshot,
    Percent,
    Volts,
    Watts,
    is_power as _power,
)
from .telemetry import Row


@dataclass(frozen=True)
class Target:
    watts: Watts
    reason: str


@dataclass(frozen=True)
class Blocked:
    state: str
    reason: str


def ess_mode(row: Row) -> str | None:
    if row["Hub"] != 4 or row["EssAssistant"] != 5:
        return None
    if row["Hub4Mode"] == 3:
        return "external"
    if row["Hub4Mode"] not in (1, 2):
        return None
    state = row["BatteryLifeState"]
    if state == 9:
        return "keep-charged"
    if state in range(1, 9):
        return "optimized-batterylife"
    if state in range(10, 13):
        return "optimized"
    return None


def charge_budget(row: Row) -> int | None:
    battery = battery_snapshot(row)
    return battery.remaining() if battery is not None else None


def battery_snapshot(row: Row) -> BatterySnapshot | None:
    """Gross ceiling for AC charging, after DC solar. Never subtract MPPT twice."""
    for i in (1, 2):
        prefix = f"Mppt{i}/"
        v, a = row[prefix + "Voltage"], row[prefix + "Current"]
        if (
            row[prefix + "Connected"] != 1
            or not _power(v)
            or v <= 0
            or not _power(a)
            or a < 0
            or type(row[prefix + "Instance"]) is not int
            or row[prefix + "Instance"] < 0
        ):
            return None
        row[prefix + "Power"] = v * a
    if row["Mppt1/Instance"] == row["Mppt2/Instance"]:
        return None
    solar = row["MpptPower"] = row["Mppt1/Power"] + row["Mppt2/Power"]
    soc, v = row["Soc"], row["Voltage"]
    ccl, ve = row["ChargeCurrentLimit"], row["VebusChargeCurrentLimit"]
    if (
        row["BmsControl"] != 1
        or row["BatteryConnected"] != 1
        or not _power(soc)
        or not 0 <= soc <= 100
        or not _power(v)
        or v <= 0
        or not _power(ccl)
        or ccl < 0
        or not _power(ve)
        or ve < 0
    ):
        return None
    return BatterySnapshot(
        Percent(soc), Volts(v), Amperes(ccl), Amperes(ve), Watts(solar)
    )


def source_matches(row: Row) -> bool:
    """System and VE.Bus can briefly disagree during an input transfer."""
    if (
        row["Phases"] != 3
        or row["VebusConnected"] != 1
        or row["Position"] not in (0, 1, 2)
    ):
        return False
    active = row["ActiveInput"]
    if row["Mode"] == "island":
        return bool(active == 240)
    if row["Mode"] == "unknown" or active not in (0, 1):
        return False
    return bool(row["Source"] == row["AcInput1" if active == 0 else "AcInput2"])


def grid_snapshot(
    row: Fields, pair: GridPair, battery: BatterySnapshot
) -> GridSnapshot | Blocked:
    if not row["EssMode"] or row["EssMode"] == "external":
        return Blocked("ess-unavailable", "unsupported-ess-mode")
    if row["DynamicEssError"] not in (None, 0) or (
        row["DynamicEssActive"] and row["DynamicEssError"] is None
    ):
        return Blocked("ess-unavailable", "dynamic-ess-error")
    setpoint, power = row["GridSetpoint"], row["BatteryPower"]
    if not _power(setpoint) or not _power(power):
        return Blocked("gx-unavailable", "invalid-grid-or-battery-power")
    return GridSnapshot(
        pair, battery, Watts(power), Watts(setpoint), row["Hub4Mode"] == 2
    )


def grid_target(grid: GridSnapshot) -> Target:
    pair, battery = grid.pair, grid.battery
    flow: float = pair.grid_w
    reason = "total"
    if grid.per_phase:
        flow = 3 * min(pair.phases_w)
        reason = "per-phase"
    # Battery power already includes MPPT. Never count charging twice.
    allowed = min(battery.bms_w, battery.solar_w + battery.remaining())
    if battery.soc == 100.0:
        allowed = 0
    excess = max(0, grid.battery_w - allowed)
    return Target(
        Watts(pair.generation_w + flow - max(0, grid.setpoint_w) - excess), reason
    )


def source_target(
    row: Row,
    pair: GridPair | str,
    pair_time: float | None,
    now: float,
    battery: BatterySnapshot | None,
) -> Target | Blocked:
    output = [row[f"L{i}/OutputPower"] for i in (1, 2, 3)]
    if battery is None or not all(map(_power, output)):
        return Blocked("gx-unavailable", "invalid-bms-mppt-or-phases")
    if row["Mode"] == "island":
        # AC-Out Quattro output is signed load minus generation.
        return Target(
            Watts(row["Generation"] + sum(output) + battery.remaining()),
            "island-balance",
        )
    if isinstance(pair, str) or row["MeterState"] != "active" or pair_time is None:
        return Blocked("meter-lost", row["MeterState"])
    row["Generation"] = pair.generation_w
    row["SampleAge"] = int(now - pair_time)
    snapshot = grid_snapshot(row, pair, battery)
    return snapshot if isinstance(snapshot, Blocked) else grid_target(snapshot)
