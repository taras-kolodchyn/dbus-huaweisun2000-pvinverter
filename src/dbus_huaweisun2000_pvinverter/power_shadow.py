"""Compare two zero-export estimates from existing PV and meter samples only."""

from collections.abc import Callable
from typing import TypeGuard

from .telemetry import Row
from .samples import (
    Fields,
    MeterSnapshot,
    InverterSnapshot,
    meter_state,
    number,
    UnixSeconds,
)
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


def empty(state: str) -> Row:
    fields: Row = dict.fromkeys(FIELDS)
    fields["State"] = state
    for mode in MODES:
        fields.update(dict.fromkeys(f"{mode}/{name}" for name in ESTIMATES))
    return fields


def _fresh(stamp: object, now: float) -> TypeGuard[float]:
    return (
        (type(stamp) is float or type(stamp) is int)
        and number(stamp) is not None
        and stamp > 0
        and 0 <= now - stamp <= MAX_AGE
    )


def _time_issue(source: str, stamp: object, now: float) -> str:
    if (
        (type(stamp) is not int and type(stamp) is not float)
        or number(stamp) is None
        or stamp <= 0
    ):
        return source + "-invalid"
    return source + ("-future" if stamp > now else "-expired")


def meter_only(meter: Fields) -> Row:
    """Estimate site export pressure without assuming any available PV."""
    reading = MeterSnapshot.parse(meter)
    return empty(reading) if isinstance(reading, str) else _meter_row(reading)


def _meter_row(reading: MeterSnapshot) -> Row:
    phases = reading.phases_w
    worst = min(phases)
    result = empty("meter-only")
    result.update(
        LastUpdateTimestamp=reading.timestamp,
        GridPower=reading.grid_w,
        LimitingPhase=phases.index(worst) + 1,
    )
    for i, power in enumerate(phases, 1):
        result[f"L{i}/GridPower"] = power
    result["Total/RequiredReduction"] = max(0, -reading.grid_w)
    result["PerPhase/RequiredReduction"] = max(0, -3 * worst)
    return result


def pv_problem(pv: Fields | None, pv_time: float, now: float) -> str | None:
    reading = InverterSnapshot.parse(pv, pv_time)
    if isinstance(reading, str):
        return reading
    return None if _fresh(reading.started, now) else "stale"


class PowerShadow:
    """Keep separate rise holds for total and symmetric three-phase estimates."""

    def __init__(self) -> None:
        self._last_pv: UnixSeconds | None = None
        self._last: UnixSeconds | None = None
        self._maximum: int | None = None
        self._limiters: dict[str, PowerLimiter] = {}

    def reset(self, state: str) -> Row:
        self._last_pv = self._last = self._maximum = None
        self._limiters.clear()
        return empty(state)

    def update(
        self, pv: Fields | None, pv_time: float, meter: Fields | None, now: float
    ) -> Row | None:
        """Return a complete diagnostic snapshot, or None between valid pairs."""
        stamp = meter.get("LastUpdateTimestamp") if meter is not None else None

        def stale(issue: str) -> Row:
            row = self.reset("stale")
            row["PairIssue"] = issue
            for name, value in (
                ("PvStartTimestamp", pv_time),
                ("MeterTimestamp", stamp),
            ):
                if number(value) is not None:
                    row[name] = value
            return row

        if meter is not None and meter.get("State") != "online":
            return self.reset(meter_state(meter))
        reading = InverterSnapshot.parse(pv, pv_time)
        if isinstance(reading, str):
            return self.reset(reading)
        if not _fresh(reading.started, now):
            return stale(_time_issue("pv", pv_time, now))
        if meter is None:
            if self._last is not None and (
                not _fresh(self._last, now) or not _fresh(self._last_pv, now)
            ):
                return stale("pair-expired")
            return None

        return self._pair(reading, meter, stamp, now, stale)

    def _pair(
        self,
        pv: InverterSnapshot,
        meter: Fields,
        stamp: object,
        now: float,
        stale: Callable[[str], Row],
    ) -> Row:
        pv_time = pv.started
        if not _fresh(stamp, now):
            return stale(_time_issue("meter", stamp, now))
        if self._last is not None and stamp <= self._last:
            return stale("meter-not-advanced")
        if self._last_pv is not None and pv_time <= self._last_pv:
            return stale("pv-not-advanced")
        if abs(stamp - pv_time) > MAX_SKEW:
            return stale("pair-skew")
        reading = MeterSnapshot.parse(meter)
        if isinstance(reading, str):
            return self.reset(reading)
        return self._estimate(pv, reading)

    def _estimate(self, pv: InverterSnapshot, meter: MeterSnapshot) -> Row:
        generation, maximum = pv.generation_w, pv.rated_w
        pv_time, stamp = pv.started, meter.timestamp
        result = _meter_row(meter)
        if self._maximum != maximum or not _fresh(self._last, stamp):
            self._limiters = {mode: PowerLimiter(maximum) for mode in MODES}
        self._last_pv, self._last, self._maximum = pv_time, stamp, maximum
        result.update(
            State="active",
            PvStartTimestamp=pv_time,
            MeterTimestamp=stamp,
            Generation=generation,
            MaxPower=maximum,
            DeviceStatus=pv.status,
        )
        # Keep other sources and loads fixed. A 3 W change in symmetric PV
        # changes each phase's flow by 1 W.
        worst = min(meter.phases_w)
        for mode, flow in (("Total", meter.grid_w), ("PerPhase", 3 * worst)):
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
