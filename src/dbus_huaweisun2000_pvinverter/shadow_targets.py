"""Source-specific Shadow Mode calculations without clocks, I/O or hold state."""

from dataclasses import dataclass

from .samples import GridPair, Percent, Watts, is_power as _power
from .telemetry import Row


@dataclass(frozen=True)
class Target:
    watts: float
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


@dataclass(frozen=True, slots=True)
class ChargeLimits:
    soc: Percent
    bms_w: Watts
    vebus_w: Watts

    def remaining(self, solar_w: Watts) -> int:
        if self.soc == 100.0:
            return 0
        return int(max(0, min(self.bms_w - solar_w, self.vebus_w)))


def charge_budget(row: Row) -> int | None:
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
    limits = ChargeLimits(Percent(soc), Watts(v * ccl), Watts(v * ve))
    return limits.remaining(Watts(solar))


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


def grid_target(row: Row, pair: GridPair, budget: int) -> Target | Blocked:
    if not row["EssMode"] or row["EssMode"] == "external":
        return Blocked("ess-unavailable", "unsupported-ess-mode")
    if row["DynamicEssError"] not in (None, 0) or (
        row["DynamicEssActive"] and row["DynamicEssError"] is None
    ):
        return Blocked("ess-unavailable", "dynamic-ess-error")
    if not _power(row["GridSetpoint"]) or not _power(row["BatteryPower"]):
        return Blocked("gx-unavailable", "invalid-grid-or-battery-power")
    flow: float = pair.grid_w
    reason = "total"
    if row["Hub4Mode"] == 2:
        flow = 3 * min(pair.phases_w)
        reason = "per-phase"
    # BatteryPower includes MPPT. Never count hypothetical charging as load.
    allowed = min(row["Voltage"] * row["ChargeCurrentLimit"], row["MpptPower"] + budget)
    if row["Soc"] == 100:
        allowed = 0
    excess = max(0, row["BatteryPower"] - allowed)
    return Target(
        pair.generation_w + flow - max(0, row["GridSetpoint"]) - excess, reason
    )


def source_target(
    row: Row, pair: GridPair | str, pair_time: float | None, now: float
) -> Target | Blocked:
    budget = row["ChargeBudget"]
    output = [row[f"L{i}/OutputPower"] for i in (1, 2, 3)]
    if budget is None or not all(map(_power, output)):
        return Blocked("gx-unavailable", "invalid-bms-mppt-or-phases")
    if row["Mode"] == "island":
        # AC-Out Quattro output is signed load minus generation.
        return Target(row["Generation"] + sum(output) + budget, "island-balance")
    if isinstance(pair, str) or row["MeterState"] != "active" or pair_time is None:
        return Blocked("meter-lost", row["MeterState"])
    row["Generation"] = pair.generation_w
    row["SampleAge"] = int(now - pair_time)
    return grid_target(row, pair, budget)
