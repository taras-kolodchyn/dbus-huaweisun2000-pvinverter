"""Validated, immutable inputs to the offline power calculations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from sys import float_info
from types import MappingProxyType
from typing import NamedTuple, NewType, TypeGuard

Watts = NewType("Watts", float)
WholeWatts = NewType("WholeWatts", int)
Volts = NewType("Volts", float)
Amperes = NewType("Amperes", float)
Percent = NewType("Percent", float)
Seconds = NewType("Seconds", float)
UnixSeconds = NewType("UnixSeconds", float)
MonotonicSeconds = NewType("MonotonicSeconds", float)
Fields = Mapping[str, object]
Phases = tuple[Watts, Watts, Watts]


def number(value: object) -> float | None:
    """Unwrap D-Bus scalar subclasses. Invalid arrays and booleans are not zero."""
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    if not -float_info.max <= value <= float_info.max:
        return None
    return int(value) if isinstance(value, int) else float(value)


def is_power(value: object) -> TypeGuard[float]:
    # The two extreme signed Modbus values are reserved.
    return (type(value) is int or type(value) is float) and -(2**31) < value < 2**31 - 1


def pv_output(pv: Fields) -> tuple[Watts, int] | None:
    """Zero is valid under a simulated limit. The live adapter also checks idle."""
    generation = pv.get("/Ac/Power")
    maximum = pv.get("/Ac/MaxPower")
    if not (
        is_power(generation)
        and is_power(maximum)
        and 0 <= generation <= maximum
        and maximum >= 1
        and int(maximum) == maximum
    ):
        return None
    return Watts(generation), int(maximum)


@dataclass(frozen=True, slots=True)
class InverterSnapshot:
    generation_w: Watts
    rated_w: WholeWatts
    status: int
    started: UnixSeconds

    @classmethod
    def parse(cls, pv: Fields | None, started: float) -> InverterSnapshot | str:
        if not pv:
            return "inverter-offline"
        if pv.get("/Ac/NumberOfPhases") != 3:
            return "unsupported-topology"
        output = pv_output(pv)
        if output is None:
            return "invalid-power"
        generation, maximum = output
        if generation == 0.0:
            return "idle"
        status = pv.get("/Diagnostics/DeviceStatus")
        if not is_power(status) or status not in (512, 513):
            return "inverter-unavailable"
        return cls(generation, WholeWatts(maximum), int(status), UnixSeconds(started))


def meter_state(row: Fields) -> str:
    state = row.get("State")
    return state if isinstance(state, str) and state else "meter-unavailable"


@dataclass(frozen=True, slots=True)
class MeterSnapshot:
    """Everything downstream uses the Victron import-positive convention."""

    grid_w: Watts
    phases_w: Phases
    timestamp: UnixSeconds

    @classmethod
    def parse(cls, row: Fields) -> MeterSnapshot | str:
        state = meter_state(row)
        if state != "online":
            return state
        if type(row.get("Type")) is not int or row["Type"] != 1:
            return "unsupported-topology"
        total = row.get("Power")
        a, b, c = (row.get(f"L{i}/Power") for i in (1, 2, 3))
        if not (is_power(total) and is_power(a) and is_power(b) and is_power(c)):
            return "invalid-meter"
        phases = (Watts(-a), Watts(-b), Watts(-c))
        if abs(total + sum(phases)) > max(5, 0.01 * sum(map(abs, phases))):
            return "meter-mismatch"
        stamp = number(row.get("LastUpdateTimestamp"))
        if stamp is None or stamp <= 0:
            return "stale"
        return cls(Watts(-total), phases, UnixSeconds(stamp))


@dataclass(frozen=True, slots=True)
class GridPair:
    generation_w: Watts
    grid_w: Watts
    phases_w: Phases
    timestamp: UnixSeconds | None
    offset: Seconds

    @classmethod
    def parse(cls, row: Fields) -> GridPair | str:
        state = meter_state(row)
        if state != "active":
            return state
        generation, total = row.get("Generation"), row.get("GridPower")
        a, b, c = (row.get(f"L{i}/GridPower") for i in (1, 2, 3))
        if not (
            is_power(generation)
            and is_power(total)
            and is_power(a)
            and is_power(b)
            and is_power(c)
        ):
            return "invalid-meter"
        # Older traces contain a single shared time. Never mix clock domains.
        stamp = number(row.get("MeterTimestamp"))
        start = number(row.get("PvStartTimestamp"))
        if (
            row.get("MeterTimestamp") is not None
            or row.get("PvStartTimestamp") is not None
        ):
            if stamp is None or start is None:
                return "stale"
            return cls(
                Watts(generation),
                Watts(total),
                (Watts(a), Watts(b), Watts(c)),
                UnixSeconds(stamp),
                Seconds(stamp - start),
            )
        return cls(
            Watts(generation),
            Watts(total),
            (Watts(a), Watts(b), Watts(c)),
            None,
            Seconds(0),
        )


class GXSnapshot(NamedTuple):
    started: MonotonicSeconds
    values: Mapping[str, float | None]

    @classmethod
    def capture(cls, started: float, fields: Fields) -> GXSnapshot:
        values = {key: number(value) for key, value in fields.items()}
        return cls(MonotonicSeconds(started), MappingProxyType(values))


@dataclass(frozen=True, slots=True)
class BatterySnapshot:
    """Contemporaneous battery and charging limits, including both MPPTs."""

    soc: Percent
    voltage: Volts
    bms_a: Amperes
    vebus_a: Amperes
    solar_w: Watts

    @property
    def bms_w(self) -> Watts:
        return Watts(self.voltage * self.bms_a)

    def remaining(self) -> WholeWatts:
        if self.soc == 100.0:
            return WholeWatts(0)
        vebus_w = self.voltage * self.vebus_a
        return WholeWatts(int(max(0, min(self.bms_w - self.solar_w, vebus_w))))


@dataclass(frozen=True, slots=True)
class GridSnapshot:
    """Validated inputs for one ESS decision, in Victron's sign convention."""

    pair: GridPair
    battery: BatterySnapshot
    battery_w: Watts
    setpoint_w: Watts
    per_phase: bool


@dataclass(frozen=True, slots=True)
class PowerLimitDecision:
    state: str
    reason: str
    target_w: WholeWatts
    limit_w: WholeWatts
    limiter_reason: str
    reduction_w: Watts

    def fields(self) -> dict[str, str | float]:
        return dict(
            State=self.state,
            Reason=self.reason,
            Target=self.target_w,
            Limit=self.limit_w,
            LimiterReason=self.limiter_reason,
            Reduction=self.reduction_w,
        )
