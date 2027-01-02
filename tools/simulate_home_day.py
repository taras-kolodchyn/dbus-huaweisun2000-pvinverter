"""Compare Total and Per Phase for one synthetic day on AC-Out. Offline only."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Any
    from simulation_types import Phases, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulate_ac_coupling import (  # noqa: E402
    CHARGER_A as CHARGER_A,
    INVERTER_W,
    NOMINAL_WH,
    PV_RATING_W as PV_RATING_W,
)
from simulate_venus_ess import (  # noqa: E402
    DEVICE_TIMERS,
    SimulatedInverter,
    Supervisor,
    ess_request,
)

MODES = ("total", "per-phase")
DAY = 86400
CAPACITY_WS = NOMINAL_WH * 3600
PHASE_CHARGE_W = 48 * CHARGER_A
DROP = 12 * 3600 + 35 * 60 + 2
OUTAGE = (13 * 3600 + 15 * 60, 13 * 3600 + 45 * 60)


@dataclass(frozen=True)
class Config:
    peak_w: int = 14000
    start_soc: float = 87
    reserve_soc: float = 80
    recharge_soc: float = 99
    charge_w: int = 15360
    discharge_w: int = 15360
    gradient: float = 0.5
    setpoint_w: int = 50
    efficiency: float = 0.95
    island_pv: bool = False
    outage: bool = True
    mppt_peak_w: int = 0
    device_ttl: int = 10

    def __post_init__(self) -> None:
        for name, upper in (
            ("peak_w", 14000),
            ("mppt_peak_w", 48 * (70 + 100)),
            ("charge_w", 3 * PHASE_CHARGE_W),
            ("discharge_w", PV_RATING_W),
            ("setpoint_w", 1000),
        ):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= upper:
                raise ValueError(f"Expected {name} from 0 to {upper} W")
        for value in (
            self.start_soc,
            self.reserve_soc,
            self.recharge_soc,
            self.gradient,
            self.efficiency,
        ):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Expected finite numeric parameters")
        if not 0 <= self.reserve_soc <= self.start_soc <= 100:
            raise ValueError("Expected 0 <= reserve SOC <= initial SOC <= 100")
        if not 0 <= self.recharge_soc <= 100:
            raise ValueError("Expected recharge SOC between 0 and 100")
        if not 0 < self.efficiency <= 1 or not 0 < self.gradient <= 100:
            raise ValueError("Expected efficiency in (0, 1] and gradient in (0, 100]")
        if type(self.device_ttl) is not int or self.device_ttl not in DEVICE_TIMERS:
            raise ValueError(f"Expected a simulated device timer in {DEVICE_TIMERS}")


@dataclass(frozen=True)
class Input:
    loads: tuple[int, ...]
    available_w: int
    vaillant_w: int = 0  # Included in loads.
    grid: bool = True
    mppt_w: int = 0


def profile(config: Config) -> Iterator[Input]:
    """Identical, deterministic inputs for both strategies. Local time, no DST."""
    # Synthetic appliance windows in minutes from midnight, end exclusive.
    appliances = (
        (6 * 60 + 50, 7 * 60 + 5, 0, 2200),
        (7 * 60, 7 * 60 + 25, 1, 1800),
        (8 * 60 + 40, 9 * 60 + 25, 2, 1700),
        (10 * 60, 11 * 60, 0, 2100),
        (11 * 60 + 20, 12 * 60 + 45, 1, 1400),
        (12 * 60 + 5, 12 * 60 + 25, 2, 900),
        (14 * 60, 15 * 60 + 10, 0, 1800),
        (16 * 60, 17 * 60, 2, 2400),
        (18 * 60, 19 * 60, 0, 2400),
        (18 * 60 + 20, 19 * 60 + 10, 1, 2100),
        (19 * 60, 22 * 60, 2, 600),
        (20 * 60, 21 * 60, 0, 1600),
    )
    heating = (
        (20, 60),
        (270, 300),
        (390, 440),
        (540, 570),
        (665, 700),
        (735, 765),
        (790, 805),
        (965, 1000),
        (1140, 1190),
        (1290, 1330),
    )
    for minute in range(DAY // 60):
        base = [310, 230, 210 + (120 if minute % 45 < 15 else 0)]
        for start, stop, phase, watts in appliances:
            if start <= minute < stop:
                base[phase] += watts
        heat = 3000 if any(a <= minute < b for a, b in heating) else 0
        for second in range(60 * minute, 60 * minute + 60):
            extra = 3000 if 12 * 3600 + 15 * 60 <= second < DROP else 0
            loads = tuple(w + heat // 3 + extra for w in base)
            sun: float = 0
            if 6 * 3600 < second < 18 * 3600:
                sun = math.sin(math.pi * (second / 3600 - 6) / 12) ** 2
                for center, half_width, depth in ((570, 16, 0.75), (880, 24, 0.8)):
                    sun *= 1 - depth * max(
                        0, 1 - abs(second / 60 - center) / half_width
                    )
            grid = not (config.outage and OUTAGE[0] <= second < OUTAGE[1])
            yield Input(
                loads,
                round(config.peak_w * sun),
                heat,
                grid,
                round(config.mppt_peak_w * sun),
            )


@dataclass(frozen=True)
class Sample:
    second: int
    loads: tuple[int, ...]
    available_w: int
    pv_w: float
    vaillant_w: int
    grid: bool
    phases: Phases
    soc: float
    battery_w: float
    loss_w: float
    unmet_w: float
    excess_w: float
    mppt_w: float
    request_w: int | None
    command_w: int | None
    limit_w: int


def dispatch(
    config: Config, mode: str, point: Input, pv: float, charge: float, discharge: float
) -> tuple[Phases, float, float, float, float, float]:
    """Balance the three converters on a common DC bus for one second."""
    target = config.setpoint_w if point.grid else 0
    demand = tuple(load - pv / 3 for load in point.loads)
    requested: Phases
    if point.grid and mode == "total":
        requested = ((sum(demand) - target) / 3,) * 3
    else:
        requested = tuple(w - target / 3 for w in demand)

    result = converters(requested, config.efficiency, charge, discharge, point.mppt_w)
    ac, battery, losses, mppt = result
    residual = tuple(w - supplied for w, supplied in zip(demand, ac))
    residual = tuple(0.0 if abs(w) < 1e-8 else w for w in residual)
    if point.grid:
        return residual, battery, losses, 0.0, 0.0, mppt
    # In an island residuals have no external sink/source. Keep them visible.
    unmet = sum(max(0, w) for w in residual)
    excess = sum(max(0, -w) for w in residual)
    return (0.0, 0.0, 0.0), battery, losses, unmet, excess, mppt


def converters(
    requested: Phases,
    eta: float,
    charge: float,
    discharge: float,
    dc_pv: float,
    phase_charge: float = PHASE_CHARGE_W,
    *,
    priority: str = "mppt",
) -> tuple[Phases, float, float, float]:
    """Share a DC bus. Positive AC means inverting, positive battery means charging."""
    into = [min(max(-w, 0) * eta, phase_charge) for w in requested]
    out = [min(max(w, 0), INVERTER_W) / eta for w in requested]
    rectified, drawn = sum(into), sum(out)
    mppt = min(dc_pv, max(0, drawn + charge - (rectified if priority == "ac" else 0)))
    if priority not in ("mppt", "ac"):
        raise ValueError("Unknown charging priority")
    # Scale only the constrained direction, preserving
    # transfers that fit through the shared DC bus even at full SOC.
    c = min(1, (drawn + charge - mppt) / rectified) if rectified else 0
    d = min(1, (rectified + mppt + discharge) / drawn) if drawn else 0
    battery = rectified * c + mppt - drawn * d
    losses = rectified * c * (1 / eta - 1) + drawn * d * (1 - eta)
    ac = tuple(b * d * eta - a * c / eta for a, b in zip(into, out))
    return ac, battery, losses, mppt


def samples(
    config: Config, mode: str, inputs: Iterable[Input] | None = None
) -> Iterator[Sample]:
    """Advance one second per input, sampling output before each new command."""
    if mode not in MODES:
        raise ValueError("Expected total or per-phase")
    if inputs is None:
        inputs = profile(config)
    energy = CAPACITY_WS * config.start_soc / 100
    reserve = CAPACITY_WS * config.reserve_soc / 100
    resume = max(reserve, CAPACITY_WS * config.recharge_soc / 100)
    full = energy >= CAPACITY_WS
    inverter = SimulatedInverter(
        PV_RATING_W, PV_RATING_W, 0, config.gradient, device_ttl=config.device_ttl
    )
    controller = None
    for t, point in enumerate(inputs):
        if full and energy <= resume:
            full = False
        charge = 0 if full else min(config.charge_w, CAPACITY_WS - energy)
        discharge = min(config.discharge_w, energy - reserve)
        available = point.available_w if point.grid or config.island_pv else 0
        inverter.available = available
        # Falling sunlight and a disconnected inverter are hard upper bounds.
        inverter.power = min(available, inverter.power)
        readback = inverter.observe(t)
        request = command = None
        if not point.grid or not available:
            controller = None
        else:
            # Do not adopt an old limit on reconnect. Wait for modeled expiry.
            if controller is None and readback == PV_RATING_W:
                controller = Supervisor(
                    "home-day", PV_RATING_W, PV_RATING_W, 3, config.device_ttl
                )
                session_start = t
            if controller is not None:
                if t % 5 == 0:
                    load_limit = ess_request(point.loads, mode, PV_RATING_W)
                    room = max(0, charge - point.mppt_w) / config.efficiency
                    request = int(
                        max(0, min(PV_RATING_W, load_limit + room - config.setpoint_w))
                    )
                command = controller.tick(
                    t - session_start, request, readback
                ).command_watts
        phases, battery, loss, unmet, excess, mppt = dispatch(
            config, mode, point, inverter.power, charge, discharge
        )
        energy = min(CAPACITY_WS, max(reserve, energy + battery))
        if energy >= CAPACITY_WS:
            full = True
        yield Sample(
            t,
            point.loads,
            point.available_w,
            inverter.power,
            point.vaillant_w,
            point.grid,
            phases,
            100 * energy / CAPACITY_WS,
            battery,
            loss,
            unmet,
            excess,
            mppt,
            request,
            command,
            readback,
        )
        inverter.advance(t, command)


def powers(row: Sample) -> Row:
    # Split direction before integration, including within a single CSV bin.
    grid = sum(row.phases)
    return {
        "load": sum(row.loads),
        "vaillant": row.vaillant_w,
        "available": row.available_w,
        "pv": row.pv_w,
        "mppt": row.mppt_w,
        "unused_pv": row.available_w - row.pv_w,
        "grid_import": max(0, grid),
        "grid_export": max(0, -grid),
        "phase_import": sum(max(0, w) for w in row.phases),
        "phase_export": sum(max(0, -w) for w in row.phases),
        "charge": max(0, row.battery_w),
        "discharge": max(0, -row.battery_w),
        "loss": row.loss_w,
        "unmet": row.unmet_w,
        "excess": row.excess_w,
    }


def clock(second: int) -> str:
    hour, remainder = divmod(second, 3600)
    minute, sec = divmod(remainder, 60)
    return f"{hour:02d}:{minute:02d}:{sec:02d}"


class _CsvBucket:
    """Aggregate one output interval independently of daily energy totals."""

    def __init__(self, writer: Any, mode: str, interval: int) -> None:
        self.writer = writer
        self.mode = mode
        self.interval = interval
        self.bucket: dict[str, float] = {}
        self.requests = self.commands = 0
        self.last_command: int | None = None
        self.last_request: int | None = None

    def add(self, row: Sample, flow: Row) -> None:
        for i, (load, grid) in enumerate(zip(row.loads, row.phases), 1):
            flow[f"load_l{i}"] = load
            flow[f"grid_l{i}"] = grid
        for k, w in flow.items():
            self.bucket[k] = self.bucket.get(k, 0) + w
        self.commands += row.command_w is not None
        self.requests += row.request_w is not None
        if row.request_w is not None:
            self.last_request = row.request_w
        if row.command_w is not None:
            self.last_command = row.command_w
        if (row.second + 1) % self.interval == 0:
            if self.mode == MODES[0] and row.second + 1 == self.interval:
                self.writer.writerow(
                    [
                        "mode",
                        "start",
                        "grid_online",
                        *(k + "_w" for k in self.bucket),
                        "soc_end_pct",
                        "requests",
                        "commands",
                        "last_request_w",
                        "last_command_w",
                        "last_readback_w",
                    ]
                )
            self.writer.writerow(
                [
                    self.mode,
                    clock(row.second + 1 - self.interval),
                    int(row.grid),
                    *(round(w / self.interval, 4) for w in self.bucket.values()),
                    round(row.soc, 6),
                    self.requests,
                    self.commands,
                    self.last_request,
                    self.last_command,
                    row.limit_w,
                ]
            )
            self.bucket.clear()
            self.commands = self.requests = 0
            self.last_request = self.last_command = None


def summarize(config: Config, mode: str, writer: Any = None, interval: int = 60) -> Row:
    """Integrate one-second samples. CSV interval affects presentation only."""
    total: dict[str, float] = {}
    csv_bucket = _CsvBucket(writer, mode, interval) if writer is not None else None
    peak_phase: float
    peak_excess: float
    phase_exports = [0.0] * 3
    peak = peak_phase = peak_excess = drop = commands = requests = 0
    export_s = phase_export_s = island_s = offline_pv = phase_export_dark = 0
    peak_time = None
    minimum = maximum = config.start_soc
    for row in samples(config, mode):
        flow = powers(row)
        for k, w in flow.items():
            total[k] = total.get(k, 0) + w
        for i, w in enumerate(row.phases):
            phase_exports[i] += max(0, -w)
        if row.available_w == 0:
            phase_export_dark += flow["phase_export"]
        if flow["grid_export"] > peak:
            peak = flow["grid_export"]
            peak_time = clock(row.second)
        peak_phase = max(peak_phase, -min(row.phases))
        peak_excess = max(peak_excess, row.excess_w)
        if DROP <= row.second < DROP + 120:
            drop += flow["grid_export"]
        commands += row.command_w is not None
        requests += row.request_w is not None
        export_s += flow["grid_export"] > 1e-6
        phase_export_s += flow["phase_export"] > 1e-6
        minimum = min(minimum, row.soc)
        maximum = max(maximum, row.soc)
        if not row.grid:
            island_s += 1
            if not config.island_pv:
                offline_pv += row.available_w
        if csv_bucket is not None:
            csv_bucket.add(row, flow)
    _verify_balance(total, row, config)
    return {
        **{k + "_kwh": round(w / 3600000, 6) for k, w in total.items()},
        "pv_offline_kwh": round(offline_pv / 3600000, 6),
        "pv_online_shortfall_kwh": round(
            (total["unused_pv"] - offline_pv) / 3600000, 6
        ),
        "grid_net_kwh": round(
            (total["grid_import"] - total["grid_export"]) / 3600000, 6
        ),
        "phase_export_without_sun_kwh": round(phase_export_dark / 3600000, 6),
        "phase_exports_kwh": [round(w / 3600000, 6) for w in phase_exports],
        "soc_min_pct": round(minimum, 4),
        "soc_max_pct": round(maximum, 4),
        "soc_end_pct": round(row.soc, 4),
        "grid_export_s": export_s,
        "phase_export_s": phase_export_s,
        "island_s": island_s,
        "peak_grid_export_w": round(peak, 3),
        "peak_grid_export_time": peak_time,
        "peak_single_phase_export_w": round(peak_phase, 3),
        "peak_island_excess_w": round(peak_excess, 3),
        "drop_120s_export_wh": round(drop / 3600, 4),
        "requests": requests,
        "commands": commands,
    }


def _verify_balance(total: dict[str, float], row: Sample, config: Config) -> None:
    balance = (
        total["pv"]
        + total["mppt"]
        + total["grid_import"]
        + total["unmet"]
        - total["load"]
        - total["loss"]
        - total["excess"]
        - total["grid_export"]
        - (row.soc - config.start_soc) * CAPACITY_WS / 100
    )
    if abs(balance) > 0.01:
        raise ArithmeticError("Daily AC/DC energy balance failed")


def compare(config: Config, writer: Any = None, interval: int = 60) -> Row:
    if interval not in (1, 60, 300, 900):
        raise ValueError("Expected 1, 60, 300 or 900 seconds")
    return {
        "model": "Synthetic AC-Out day. No hardware, voltage or protection model.",
        "config": asdict(config),
        "battery_wh": NOMINAL_WH,
        "rating_w": PV_RATING_W,
        "load_drop": clock(DROP),
        "grid_outage": list(map(clock, OUTAGE)) if config.outage else [],
        "modes": {mode: summarize(config, mode, writer, interval) for mode in MODES},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = Config()
    for field, value in asdict(defaults).items():
        if type(value) is not bool:
            parser.add_argument(
                "--" + field.replace("_", "-"),
                default=value,
                type=int if field.endswith("_w") or field == "device_ttl" else float,
            )
    parser.add_argument(
        "--island-pv",
        action="store_true",
        help="Stress case: keep PV producing during islanding without ESS requests",
    )
    parser.add_argument("--no-outage", dest="outage", action="store_false")
    parser.add_argument("--csv", action="store_true", help="Print interval averages")
    parser.add_argument("--interval", type=int, choices=(1, 60, 300, 900), default=60)
    args = vars(parser.parse_args())
    writer = csv.writer(sys.stdout, lineterminator="\n") if args.pop("csv") else None
    interval = args.pop("interval")
    try:
        config = Config(**args)
    except ValueError as exc:
        parser.error(str(exc))
    result = compare(config, writer, interval)
    if writer is None:
        print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
