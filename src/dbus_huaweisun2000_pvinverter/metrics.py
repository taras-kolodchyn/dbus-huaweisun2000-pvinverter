"""D-Bus metric schema and the subset populated from numeric registers."""

from typing import NotRequired, TypedDict

from .sun2000_modbus.registers import InverterEquipmentRegister as Register


class RegisterMetric(TypedDict):
    initial: float
    formatter: str
    register: Register


class DerivedMetric(TypedDict):
    initial: float | str | None
    formatter: NotRequired[str]


def _metric(initial: float | str | None, formatter: str | None = None) -> DerivedMetric:
    spec: DerivedMetric = {"initial": initial}
    if formatter is not None:
        spec["formatter"] = formatter
    return spec


DIRECT_REGISTER_METRICS = {
    "/Ac/Power": RegisterMetric(
        initial=0, formatter="w", register=Register.ActivePower
    ),
    "/Ac/L1/Current": RegisterMetric(
        initial=0, formatter="a", register=Register.PhaseACurrent
    ),
    "/Ac/L1/Voltage": RegisterMetric(
        initial=0, formatter="v", register=Register.PhaseAVoltage
    ),
    "/Ac/L2/Current": RegisterMetric(
        initial=0, formatter="a", register=Register.PhaseBCurrent
    ),
    "/Ac/L2/Voltage": RegisterMetric(
        initial=0, formatter="v", register=Register.PhaseBVoltage
    ),
    "/Ac/L3/Current": RegisterMetric(
        initial=0, formatter="a", register=Register.PhaseCCurrent
    ),
    "/Ac/L3/Voltage": RegisterMetric(
        initial=0, formatter="v", register=Register.PhaseCVoltage
    ),
    "/Dc/Power": RegisterMetric(initial=0, formatter="w", register=Register.InputPower),
    "/Ac/MaxPower": RegisterMetric(
        initial=20000,
        formatter="w",
        register=Register.MaximumActivePower,
    ),
}

DERIVED_SERVICE_METRICS = {
    "/Ac/NumberOfPhases": _metric(0, formatter="n"),
    "/Ac/Current": _metric(0, formatter="a"),
    "/Ac/Voltage": _metric(0, formatter="v"),
    "/Ac/Energy/Forward": _metric(None, formatter="kwh"),
    "/Ac/Energy/Today": _metric(None, formatter="wh"),
    "/Yield/Power": _metric(0, formatter="w"),
    "/Pv/V": _metric(0, formatter="v"),
    "/Pv/I": _metric(0, formatter="a"),
    "/Dc/0/Voltage": _metric(0, formatter="v"),
    "/Dc/0/Current": _metric(0, formatter="a"),
    "/Ac/L1/Power": _metric(0, formatter="w"),
    "/Ac/L1/Frequency": _metric(None, formatter="hz"),
    "/Ac/L1/Energy/Forward": _metric(None, formatter="kwh"),
    "/Ac/L1/Energy/Today": _metric(None, formatter="wh"),
    "/Ac/StatusCode": _metric(None, formatter="n"),
    "/Ac/L2/Power": _metric(0, formatter="w"),
    "/Ac/L2/Frequency": _metric(None, formatter="hz"),
    "/Ac/L2/Energy/Forward": _metric(None, formatter="kwh"),
    "/Ac/L2/Energy/Today": _metric(None, formatter="wh"),
    "/Ac/L3/Power": _metric(0, formatter="w"),
    "/Ac/L3/Frequency": _metric(None, formatter="hz"),
    "/Ac/L3/Energy/Forward": _metric(None, formatter="kwh"),
    "/Ac/L3/Energy/Today": _metric(None, formatter="wh"),
    "/Status": _metric(""),
}

SERVICE_METRICS: dict[str, RegisterMetric | DerivedMetric] = {
    **DIRECT_REGISTER_METRICS,
    **DERIVED_SERVICE_METRICS,
}

# Every new measurement expires with its sample unless explicitly retained.
# Status text is set separately so it can describe an offline transition.
RETAINED_METRICS = frozenset(
    {
        "/Ac/NumberOfPhases",
        *(
            f"/Ac/{prefix}Energy/{period}"
            for prefix in ("", "L1/", "L2/", "L3/")
            for period in ("Forward", "Today")
        ),
    }
)
LIVE_METRICS = tuple(
    path
    for path in SERVICE_METRICS
    if path not in RETAINED_METRICS and path != "/Status"
) + ("/StatusCode", "/Diagnostics/DeviceStatus", "/Latency")
