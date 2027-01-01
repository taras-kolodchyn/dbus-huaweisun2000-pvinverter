"""Compare two zero-export estimates from existing PV and meter samples only."""

import math

from .power_limiter import PowerLimiter

ROOT = "/Diagnostics/Shadow/"
MAX_SKEW = 3
MAX_AGE = 12
MODES = ("Total", "PerPhase")
FIELDS = (
    "LastUpdateTimestamp",
    "PvStartTimestamp",
    "MeterTimestamp",
    "PairIssue",
    "Generation",
    "MaxPower",
    "DeviceStatus",
    "GridPower",
    "L1/GridPower",
    "L2/GridPower",
    "L3/GridPower",
    "LimitingPhase",
)
ESTIMATES = (
    "RequiredReduction",
    "Target",
    "Limit",
    "Reduction",
    "RampSlowSeconds",
    "RampFastSeconds",
    "Reason",
)


def empty(state):
    fields = dict.fromkeys(FIELDS)
    fields["State"] = state
    for mode in MODES:
        fields.update(dict.fromkeys(f"{mode}/{name}" for name in ESTIMATES))
    return fields


def _power(value):
    # Signed 32-bit Huawei power readings exclude the two sentinel values.
    return type(value) in (float, int) and -(2**31) < value < 2**31 - 1


def _fresh(stamp, now):
    return type(stamp) in (int, float) and stamp > 0 and 0 <= now - stamp <= MAX_AGE


def _time_issue(source, stamp, now):
    if type(stamp) not in (int, float) or not math.isfinite(stamp) or stamp <= 0:
        return source + "-invalid"
    return source + ("-future" if stamp > now else "-expired")


def meter_only(meter):
    """Estimate site export pressure without assuming any available PV."""
    if meter.get("State") != "online":
        return empty(meter.get("State") or "meter-unavailable")
    if type(meter.get("Type")) is not int or meter["Type"] != 1:
        return empty("unsupported-topology")
    total = meter.get("Power")
    phases = [meter.get(f"L{i}/Power") for i in (1, 2, 3)]
    if not all(_power(w) for w in [total, *phases]):
        return empty("invalid-meter")
    if abs(total - sum(phases)) > max(5, 0.01 * sum(map(abs, phases))):
        return empty("meter-mismatch")

    # Huawei reports export as positive. Expose the Victron sign here.
    worst = max(phases)
    result = empty("meter-only")
    result.update(
        LastUpdateTimestamp=meter["LastUpdateTimestamp"],
        GridPower=-total,
        LimitingPhase=phases.index(worst) + 1,
    )
    for i, power in enumerate(phases, 1):
        result[f"L{i}/GridPower"] = -power
    result["Total/RequiredReduction"] = max(0, total)
    result["PerPhase/RequiredReduction"] = max(0, 3 * worst)
    return result


def pv_problem(pv, pv_time, now):
    if not pv:
        return "inverter-offline"
    generation = pv.get("/Ac/Power")
    maximum = pv.get("/Ac/MaxPower")
    if pv.get("/Ac/NumberOfPhases") != 3:
        return "unsupported-topology"
    if not (
        _power(generation)
        and _power(maximum)
        and 0 <= generation <= maximum
        and maximum >= 1
        and int(maximum) == maximum
    ):
        return "invalid-power"
    if generation == 0:
        return "idle"
    status = pv.get("/Diagnostics/DeviceStatus")
    if status not in (512, 513):
        return "inverter-unavailable"
    if not _fresh(pv_time, now):
        return "stale"
    return None


class PowerShadow:
    """Keep separate rise holds for total and symmetric three-phase estimates."""

    def __init__(self):
        self._last_pv = None
        self._last = None
        self._maximum = None
        self._limiters = {}

    def reset(self, state):
        self._last_pv = self._last = self._maximum = None
        self._limiters.clear()
        return empty(state)

    def update(self, pv, pv_time, meter, now):
        """Return a complete diagnostic snapshot, or None between valid pairs."""
        stamp = meter.get("LastUpdateTimestamp") if meter is not None else None

        def stale(issue):
            row = self.reset("stale")
            row["PairIssue"] = issue
            for name, value in (
                ("PvStartTimestamp", pv_time),
                ("MeterTimestamp", stamp),
            ):
                if type(value) in (float, int) and math.isfinite(value):
                    row[name] = value
            return row

        if meter is not None and meter.get("State") != "online":
            return self.reset(meter.get("State") or "meter-unavailable")
        problem = pv_problem(pv, pv_time, now)
        if problem == "stale":
            return stale(_time_issue("pv", pv_time, now))
        if problem:
            return self.reset(problem)
        generation = pv["/Ac/Power"]
        maximum = pv["/Ac/MaxPower"]
        status = pv["/Diagnostics/DeviceStatus"]
        if meter is None:
            if self._last is not None and (
                not _fresh(self._last, now) or not _fresh(self._last_pv, now)
            ):
                return stale("pair-expired")
            return None

        if not _fresh(stamp, now):
            return stale(_time_issue("meter", stamp, now))
        if self._last is not None and stamp <= self._last:
            return stale("meter-not-advanced")
        if self._last_pv is not None and pv_time <= self._last_pv:
            return stale("pv-not-advanced")
        if abs(stamp - pv_time) > MAX_SKEW:
            return stale("pair-skew")
        result = meter_only(meter)
        if result["State"] != "meter-only":
            return self.reset(result["State"])

        maximum = int(maximum)
        if self._maximum != maximum or not _fresh(self._last, stamp):
            self._limiters = {mode: PowerLimiter(maximum) for mode in MODES}
        self._last_pv, self._last, self._maximum = pv_time, stamp, maximum
        result.update(
            State="active",
            PvStartTimestamp=pv_time,
            MeterTimestamp=stamp,
            Generation=generation,
            MaxPower=maximum,
            DeviceStatus=int(status),
        )
        # Keep other sources and loads fixed. A 3 W change in symmetric PV
        # changes each phase's flow by 1 W.
        worst = result[f"L{result['LimitingPhase']}/GridPower"]
        for mode, flow in (("Total", result["GridPower"]), ("PerPhase", 3 * worst)):
            target = int(max(0, min(maximum, generation + flow)))
            decision = self._limiters[mode].update(stamp, target)
            reduction = max(0, generation - decision.limit_watts)
            result[f"{mode}/Target"] = target
            result[f"{mode}/Limit"] = decision.limit_watts
            result[f"{mode}/Reduction"] = reduction
            result[f"{mode}/RampSlowSeconds"] = round(reduction / (maximum * 0.005), 2)
            result[f"{mode}/RampFastSeconds"] = round(reduction / (maximum * 0.05), 2)
            result[f"{mode}/Reason"] = decision.reason
        return result
