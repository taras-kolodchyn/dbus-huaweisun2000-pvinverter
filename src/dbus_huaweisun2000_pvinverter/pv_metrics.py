"""Pure calculations for Huawei PV, AC and energy paths. No bus I/O."""

from collections.abc import Iterable, Mapping

Measurement = tuple[float | None, float | None]
Metrics = dict[str, float | None]


def pv_summary(strings: Iterable[Measurement], dc_power: float | None) -> Metrics:
    """Weight voltages by string current, falling back to open-circuit voltage."""
    voltages: list[float] = []
    weighted = amps = 0.0
    for voltage, current in strings:
        if voltage is None or voltage <= 0:
            continue
        voltages.append(voltage)
        if current is not None and current > 0:
            weighted += voltage * current
            amps += current

    volts = None
    if amps:
        volts = round(weighted / amps, 1)
    elif voltages:
        volts = round(sum(voltages) / len(voltages), 1)

    current = None
    if volts:
        if dc_power is not None:
            current = round(dc_power / volts, 1)
        elif amps:
            current = round(amps, 1)
    return {
        "/Pv/V": volts,
        "/Pv/I": current,
        "/Yield/Power": dc_power,
        "/Dc/0/Voltage": volts,
        "/Dc/0/Current": current,
    }


def energy_summary(
    forward_kwh: float | None, today_wh: float | None, phases: int
) -> Metrics:
    """Keep all three daily paths unknown when the counter is unavailable."""
    result: Metrics = {}
    for label, total, precision in (
        ("Forward", forward_kwh, 2),
        ("Today", today_wh, 1),
    ):
        result[f"/Ac/Energy/{label}"] = total
        for phase in range(1, 4):
            share = None
            if total is not None:
                share = round(total / phases, precision) if phase <= phases else 0.0
            result[f"/Ac/L{phase}/Energy/{label}"] = share
    return result


def ac_summary(
    values: Mapping[str, float | None],
    phases: int,
    frequency: float | None,
    power_factor: float | None,
    correction: float,
) -> Metrics:
    """Calculate phase powers from the same snapshot, excluding absent voltages."""
    volts = [values[f"/Ac/L{i}/Voltage"] for i in range(1, 4)]
    amps = [values[f"/Ac/L{i}/Current"] for i in range(1, 4)]
    present = [v for v in volts if v]
    voltage = (
        volts[0]
        if phases == 1
        else (round(sum(present) / len(present), 1) if present else None)
    )
    result: Metrics = {
        "/Ac/NumberOfPhases": phases,
        "/Ac/Voltage": voltage,
        "/Ac/Current": (
            None if None in amps else round(sum(a for a in amps if a is not None), 1)
        ),
    }
    for i, (v, a) in enumerate(zip(volts, amps), 1):
        result[f"/Ac/L{i}/Frequency"] = frequency
        result[f"/Ac/L{i}/Power"] = (
            None
            if power_factor is None or v is None or a is None
            else power_factor * v * a * correction
        )
    return result
