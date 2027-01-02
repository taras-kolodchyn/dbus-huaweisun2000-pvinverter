"""In-memory AC coupling faults. Prescribed transients, no hardware adapters."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any
    from quattro_balance import Flow
    from simulation_types import Phases, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))

from quattro_balance import (  # noqa: E402
    CAPACITY_WS,
    DC_V,
    DISCHARGE_A,
    ZERO,
    balance,
)
from simulate_ac_coupling import (  # noqa: E402
    CHARGER_A,
    DERATING,
    INVERTER_W,
    PV_RATING_W as RATING,
)
from simulate_venus_ess import (  # noqa: E402
    DEVICE_TIMERS,
    SimulatedInverter,
    Supervisor,
)
from simulate_victron_shadow import VictronShadow, gx_sample  # noqa: E402
from ess_source_recovery import SourceRecovery  # noqa: E402

FAULTS = ("none", "cerbo", "dongle", "meter", "bms", "cerbo-bms", "meter-stale")
SOURCES = ("grid", "island", "generator")
POLICIES = ("legacy", "source")
TICKS = 10
EPS = 1e-6


def _check(name: str, x: float, lo: float, hi: float, whole: bool = False) -> None:
    if type(x) not in ((int,) if whole else (int, float)) or not lo <= x <= hi:
        raise ValueError(f"Invalid {name}, expected {lo} to {hi}")


@dataclass(frozen=True)
class Emergency:
    source: str = "island"
    fault: str = "none"
    fault_at: int = 0
    restore_s: int | None = None
    generator_s: int = 5
    seconds: int = 120
    position: int = 1
    pv_w: int = 14000
    initial_limit_w: int = 14000
    loads_w: Phases = (1000, 1000, 1000)
    soc_pct: float = 100
    ccl_a: float = 0
    dcl_a: float = DISCHARGE_A
    mppt_w: int = 0
    priority: str = "mppt"
    gradient: float = 0.5
    delay_s: int = 2
    device_ttl: int = 90
    retained_limit: bool = False
    derating: str = "none"
    rise_s: float = 1.5
    trip_delay_s: float | None = None
    policy: str = "legacy"
    grid_return_s: int | None = None

    def __post_init__(self) -> None:

        if self.source not in SOURCES or self.fault not in FAULTS:
            raise ValueError("Unknown source or fault")
        if self.policy not in POLICIES:
            raise ValueError("Unknown recovery policy")
        if self.priority not in ("mppt", "ac") or self.derating not in DERATING:
            raise ValueError("Unknown priority or frequency response")
        if self.fault == "meter-stale" and self.source != "grid":
            raise ValueError("A frozen grid meter requires the grid source")
        self._validate_timing()
        self._validate_power()
        self._validate_protection()

    def _validate_protection(self) -> None:
        if (
            type(self.device_ttl) is not int
            or (
                self.device_ttl not in DEVICE_TIMERS
                and not (
                    self.device_ttl == 0
                    and self.policy == "source"
                    and not self.retained_limit
                )
            )
            or type(self.retained_limit) is not bool
        ):
            raise ValueError("Unknown timer or expiry behavior")
        _check("rise time", self.rise_s, 0.1, 600)
        if self.trip_delay_s is not None:
            _check("trip delay", self.trip_delay_s, 0, 600)
        if self.trip_delay_s is not None or self.derating != "none":
            if self.position != 1 or self.island_end == 0:
                raise ValueError(
                    "Frequency experiments require AC-Out and an island interval"
                )

    def _validate_power(self) -> None:
        _check("position", self.position, 1, 2, True)
        _check("PV", self.pv_w, 0, 14000, True)
        _check("initial limit", self.initial_limit_w, 0, RATING, True)
        if not isinstance(self.loads_w, tuple) or len(self.loads_w) != 3:
            raise ValueError("Expected loads on three phases")
        for w in self.loads_w:
            _check("phase load", w, 0, 30000)
        _check("SOC", self.soc_pct, 20, 100)
        _check("CCL", self.ccl_a, 0, 420)
        _check("DCL", self.dcl_a, 0, DISCHARGE_A)
        _check("MPPT", self.mppt_w, 0, 30000, True)
        _check("gradient", self.gradient, 0.001, 100)
        _check("delay", self.delay_s, 0, 60, True)

    def _validate_timing(self) -> None:
        _check("seconds", self.seconds, 1, 600, True)
        _check("fault time", self.fault_at, 0, self.seconds - 1, True)
        if self.fault == "none" and (self.fault_at or self.restore_s is not None):
            raise ValueError("Fault timing requires a fault")
        if self.restore_s is not None:
            _check(
                "restoration", self.restore_s, self.fault_at + 1, self.seconds - 1, True
            )
        _check("generator time", self.generator_s, 0, 600, True)
        if self.source == "generator" and self.generator_s >= self.seconds:
            raise ValueError("Generator must connect within the study")
        if self.grid_return_s is not None:
            if self.source == "grid":
                raise ValueError("Grid return requires a prior disconnection")
            start = self.generator_s if self.source == "generator" else 0
            _check("grid return", self.grid_return_s, start + 1, self.seconds - 1, True)

    @property
    def island_end(self) -> int:
        return {
            "island": self.grid_return_s or self.seconds,
            "grid": 0,
            "generator": self.generator_s,
        }[self.source]

    def status(self, t: int) -> tuple[str, str]:
        source = "island" if t < self.island_end else self.source
        if self.grid_return_s is not None and t >= self.grid_return_s:
            source = "grid"
        fault = (
            self.fault
            if self.fault_at <= t and (self.restore_s is None or t < self.restore_s)
            else "none"
        )
        return source, fault


def protection(c: Emergency, t: float) -> tuple[float | None, float, bool]:
    """Independent, prescribed island sweep. Trip stays latched on transfer."""
    if (
        c.source == "grid"
        or c.position == 2
        or (c.derating == "none" and c.trip_delay_s is None)
    ):
        return None, c.pv_w, False
    trip = None if c.trip_delay_s is None else round(c.rise_s + c.trip_delay_s, 10)
    tripped = trip is not None and trip <= c.island_end and t >= trip
    hz = None if t >= c.island_end else 50 + 1.5 * min(1, t / c.rise_s)
    cap: float = c.pv_w
    if hz is not None and hz >= 50.2 and c.derating != "none":
        base = min(c.pv_w, c.initial_limit_w) if c.derating == "initial" else RATING
        cap = min(cap, base * (1 - 0.52 * (hz - 50.2) / 1.3))
    return hz, 0 if tripped else cap, tripped


def _flow(
    c: Emergency, source: str, bms: bool, pv: float, energy: float, dt: float
) -> Flow:
    # The input of an island cannot sink power. Request zero on each phase
    # and keep both signs of the residual rather than cancelling phases.
    charge = min(c.ccl_a * DC_V, max(0, CAPACITY_WS - energy) / dt) if bms else 0
    discharge = (
        min(c.dcl_a * DC_V, max(0, energy - 0.2 * CAPACITY_WS) / dt) if bms else 0
    )
    targets = ZERO if source == "island" and bms else None
    return balance(
        2,
        c.position,
        c.loads_w,
        pv,
        targets,
        discharge,
        charge=charge,
        mppt=c.mppt_w if bms else 0,
        priority=c.priority,
    )


def _observe(
    shadow: VictronShadow,
    c: Emergency,
    now: int,
    source: str,
    fault: str,
    energy: float,
    pv: float,
    flow: Flow,
) -> Row:
    """Recompute the existing driver's diagnostic proposal using synthetic GX data."""
    code, active = {"grid": (1, 1), "island": (240, 240), "generator": (2, 0)}[source]
    gx = gx_sample(
        Source=code,
        ActiveInput=active,
        Voltage=DC_V,
        Soc=100 * energy / CAPACITY_WS,
        BatteryPower=flow.battery,
        ChargeCurrentLimit=c.ccl_a,
        VebusChargeCurrentLimit=3 * CHARGER_A,
        BatteryConnected=int(fault not in ("bms", "cerbo-bms")),
        GridSetpoint=0,
        Hub4Mode=2,
    )
    for i in (1, 2):
        gx[f"Mppt{i}/Voltage"] = DC_V
        gx[f"Mppt{i}/Current"] = flow.mppt / 2 / DC_V
    meter: Row = dict(State="offline")
    if source == "grid" and fault != "meter":
        meter = dict(State="active", Generation=pv, GridPower=sum(flow.grid))
    for i in range(3):
        gx[f"L{i+1}/InputPower"] = flow.active_in[i] if source != "island" else None
        gx[f"L{i+1}/OutputPower"] = flow.output[i]
        if meter["State"] == "active":
            meter[f"L{i+1}/GridPower"] = flow.grid[i]
    # No new pair while frozen. Let the driver age the previous pair.
    shadow.observe(
        now,
        {"/Ac/Power": pv, "/Ac/MaxPower": RATING},
        None,
        None if fault == "meter-stale" else meter,
    )
    return shadow.evaluate(now, (now, gx), c.position)


class Control:
    """Seed one pre-event lease. Advance physical expiry even without Cerbo."""

    sup: SourceRecovery | Supervisor
    expired: int | None

    def __init__(self, c: Emergency) -> None:
        self.c = c
        self.shadow = VictronShadow()
        if c.policy == "source":
            self.sup = SourceRecovery("lab", RATING, c.device_ttl)
        else:
            self.sup = Supervisor(
                "lab", RATING, RATING, 3, c.device_ttl, rise_hold="placement"
            )
        self.inv = SimulatedInverter(
            RATING,
            RATING,
            c.pv_w,
            c.gradient,
            device_ttl=c.device_ttl,
            retained_limit=c.retained_limit,
            response_delay=c.delay_s,
        )
        # The last renewal is one second before the load change. The plant
        # has already reached that limit. No pre-event energy is integrated.
        if isinstance(self.sup, SourceRecovery):
            plan = self.sup.tick(0, c.initial_limit_w, RATING, source="grid")
        else:
            plan = self.sup.tick(0, c.initial_limit_w, RATING)
        self.inv.dispatch(0, plan.command_watts)
        self.inv.power = min(c.pv_w, c.initial_limit_w)
        self.inv.ramp_start = 0
        self.was_off = False
        self.expired = None

    def tick(self, t: int, source: str, fault: str, energy: float) -> Row:
        now = t + 1
        inv = self.inv
        before = inv.limit
        visible = inv.observe(now)
        if before != inv.limit:
            self.expired = t
        separate = self.c.position == 2 and source != "grid"
        _, cap, tripped = protection(self.c, t)
        pv = 0 if separate else min(inv.power, cap)
        off = fault in ("cerbo", "cerbo-bms")
        online = not (off or separate or tripped or fault == "dongle")
        request = command = None
        state = "cerbo-off" if off else "dongle-offline"
        if separate:
            state = "separate-input"
        elif tripped:
            state = "tripped"
        planner = "stopped"
        meter_state = None
        if not off:
            self._resume_after_outage()
            if online:
                flow = _flow(self.c, source, fault != "bms", pv, energy, 1)
                obs = _observe(
                    self.shadow, self.c, now, source, fault, energy, pv, flow
                )
                state = obs["State"]
                meter_state = obs["MeterState"]
                # A cached decision must not become a new ESS heartbeat.
                if fault != "meter-stale":
                    request = obs["Limit"]
            else:
                self.shadow = VictronShadow()
            if isinstance(self.sup, SourceRecovery):
                # Only the GX snapshot identifies the supply to the controller.
                mode = None
                if online and obs["Reason"] != "unknown-source-or-topology":
                    mode = obs["Mode"]
                plan = self.sup.tick(
                    now,
                    request,
                    visible if online else None,
                    source=mode,
                    recovering=state == "recovering",
                )
            else:
                plan = self.sup.tick(now, request, visible if online else None)
            command = plan.command_watts
            planner = plan.state
        self.was_off = off
        initial = inv.power
        inv.advance(now, command)
        return dict(
            state=state,
            meter_state=meter_state,
            planner=planner,
            request_w=request,
            command_w=command,
            observed_limit_w=visible if online else None,
            device_limit_w=inv.limit,
            initial=initial,
            end=inv.power,
            separate=separate,
        )

    def _resume_after_outage(self) -> None:
        if self.was_off:
            # A restarted GX retains only the simulated intent journal.
            if isinstance(self.sup, Supervisor):
                self.sup.planner = self.sup.recovery = None
            self.shadow = VictronShadow()


def _intervals(
    c: Emergency, second: int, control: Row
) -> Iterator[tuple[float, float, float | None, bool, float]]:
    # Split at ramp completion, frequency knees and disconnection. Use the
    # midpoint for each <=100 ms interval, including fractional trip delays.
    start = control["initial"]
    delta = control["end"] - start
    slope = math.copysign(RATING * c.gradient / 100, delta) if delta else 0
    cuts = {second + i / TICKS for i in range(TICKS + 1)}
    for event in (
        c.rise_s * 0.2 / 1.5,
        c.rise_s,
        round(c.rise_s + (c.trip_delay_s or 0), 10),
    ):
        if second < event < second + 1:
            cuts.add(event)
    if slope:
        stop = second + delta / slope
        if second < stop < second + 1:
            cuts.add(stop)
    times = sorted(cuts)
    for left, right in zip(times, times[1:]):
        if right - left < 1e-10:
            continue
        t = (left + right) / 2
        hz, cap, tripped = protection(c, t)
        remote = start + math.copysign(
            min(abs(delta), abs(slope) * (t - second)), delta
        )
        pv = 0 if control["separate"] else min(cap, remote)
        yield left, right - left, hz, tripped, pv


def frames(c: Emergency) -> Iterator[Row]:
    energy = CAPACITY_WS * c.soc_pct / 100
    control = Control(c)
    for second in range(c.seconds):
        source, fault = c.status(second)
        bms = fault not in ("bms", "cerbo-bms")
        plan = control.tick(second, source, fault, energy)
        for t, dt, hz, tripped, pv in _intervals(c, second, plan):
            flow = _flow(c, source, bms, pv, energy, dt)
            energy += flow.battery * dt
            if not 0.2 * CAPACITY_WS - 1e-6 <= energy <= CAPACITY_WS + 1e-6:
                raise ArithmeticError("SOC outside the modeled range")
            residual = tuple(w if abs(w) > EPS else 0 for w in flow.grid)
            island = source == "island"
            reverse = sum(max(0, -w) for w in residual)
            yield dict(
                t=t,
                dt=dt,
                source=source,
                fault=fault,
                state="tripped" if tripped else plan["state"],
                planner=plan["planner"],
                request_w=plan["request_w"] if t == second else None,
                command_w=plan["command_w"] if t == second else None,
                observed_limit_w=plan["observed_limit_w"] if t == second else None,
                device_limit_w=plan["device_limit_w"],
                expired_s=control.expired,
                pv_on_bus=not (tripped or plan["separate"]),
                bms_connected=bms,
                meter_state=plan["meter_state"],
                meter_available=source == "grid"
                and fault not in ("meter", "meter-stale"),
                frequency_hz=hz,
                tripped=tripped,
                pv_w=pv,
                converter_w=flow.converter,
                mppt_w=flow.mppt,
                battery_w=flow.battery,
                soc=100 * energy / CAPACITY_WS,
                loss_w=flow.loss,
                phase_residual_w=residual,
                unabsorbed_w=reverse if island else 0,
                unmet_w=sum(max(0, w) for w in residual) if island else 0,
                grid_export_w=max(0, -sum(residual)) if source == "grid" else 0,
                generator_reverse_w=reverse if source == "generator" else 0,
                generator_net_w=sum(residual) if source == "generator" else 0,
                above_phase_w=(
                    sum(max(0, w - INVERTER_W) for w in flow.output) if island else 0
                ),
            )


def simulate(c: Emergency, trace: bool = False) -> Row:
    rows = list(frames(c))

    def first(predicate: Callable[..., Any]) -> float | None:
        return next((r["t"] for r in rows if predicate(r)), None)

    def metric(field: str) -> Row:
        return dict(
            peak_w=max(r[field] for r in rows),
            wh=math.fsum(r[field] * r["dt"] for r in rows) / 3600,
            seconds=math.fsum(r["dt"] for r in rows if r[field] > EPS),
            end_w=rows[-1][field],
        )

    summary = {
        k: metric(k + "_w")
        for k in (
            "unabsorbed",
            "unmet",
            "generator_reverse",
            "grid_export",
            "above_phase",
        )
    }
    warnings = [name for name, m in summary.items() if m["peak_w"] > EPS]
    if any(r["planner"] == "conflict" for r in rows):
        warnings.append("ownership-conflict")
    if summary["unabsorbed"]["end_w"] > EPS:
        warnings.append("surplus-at-horizon")
    if any(r["command_w"] == RATING and r["source"] != "grid" for r in rows):
        warnings.append("release-without-grid")
    if any(
        r["expired_s"] == r["t"] and r["pv_on_bus"] and r["source"] != "grid"
        for r in rows
    ):
        warnings.append("expiry-without-grid")
    # A return of surplus after settling can be hidden by a small total Wh.
    resumed = None
    for previous, current in zip(rows, rows[1:]):
        if (
            previous["source"] == current["source"] == "island"
            and previous["unabsorbed_w"] <= EPS < current["unabsorbed_w"]
        ):
            resumed = current["t"]
            warnings.append("surplus-onset-after-balance")
            break
    first_capped = (
        -1
        if c.initial_limit_w < RATING
        else first(lambda r: r["device_limit_w"] < RATING)
    )
    report = dict(
        case=asdict(c),
        surplus_onset_after_balance_s=resumed,
        warnings=warnings,
        model=(
            "Synthetic power balance and assumed frequency sweep. "
            "No voltage, stability or protection prediction."
        ),
        first_trip_s=first(lambda r: r["tripped"]),
        device_expired_s=rows[-1]["expired_s"],
        first_release_observed_s=first(
            lambda r: first_capped is not None
            and r["t"] > first_capped
            and r["observed_limit_w"] == RATING
        ),
        first_cut_s=first(
            lambda r: r["command_w"] is not None and r["command_w"] < c.initial_limit_w
        ),
        final_limit_w=rows[-1]["device_limit_w"],
        final_soc=rows[-1]["soc"],
        battery_charge_wh=math.fsum(max(0, r["battery_w"]) * r["dt"] for r in rows)
        / 3600,
        battery_discharge_wh=math.fsum(max(0, -r["battery_w"]) * r["dt"] for r in rows)
        / 3600,
        commands=[
            (r["t"], r["command_w"], r["planner"])
            for r in rows
            if r["command_w"] is not None
        ],
        **summary,
    )
    if trace:
        report["trace"] = rows
    return report


def sweep(c: Emergency) -> Iterator[Row]:
    """Cross all independent failures with the same load, battery and timing."""
    if c.grid_return_s is not None:
        raise ValueError("Select a single source to study grid return")
    for source in SOURCES:
        if source == "generator" and c.generator_s >= c.seconds:
            continue
        has_island = source == "island" or (source == "generator" and c.generator_s > 0)
        for fault in FAULTS:
            if fault == "meter-stale" and source != "grid":
                continue
            case = replace(
                c,
                source=source,
                fault=fault,
                fault_at=c.fault_at if fault != "none" else 0,
                restore_s=c.restore_s if fault != "none" else None,
                derating=c.derating if has_island else "none",
                trip_delay_s=c.trip_delay_s if has_island else None,
            )
            yield simulate(case)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", choices=SOURCES, help="Generator follows an island interval"
    )
    parser.add_argument("--fault", choices=FAULTS)
    parser.add_argument(
        "--policy", choices=POLICIES, help="Limit recovery model (default legacy)"
    )
    parser.add_argument(
        "--position", type=int, choices=(1, 2), help="1 AC-Out, 2 AC-In 2"
    )
    parser.add_argument("--loads-w", type=float, nargs=3, metavar=("L1", "L2", "L3"))
    for key in (
        "fault-at",
        "restore-s",
        "generator-s",
        "grid-return-s",
        "seconds",
        "pv-w",
        "initial-limit-w",
        "mppt-w",
        "delay-s",
    ):
        parser.add_argument("--" + key, type=int)
    for key in ("soc-pct", "ccl-a", "dcl-a", "gradient", "rise-s", "trip-delay-s"):
        parser.add_argument("--" + key, type=float)
    parser.add_argument("--derating", choices=DERATING)
    parser.add_argument("--priority", choices=("mppt", "ac"))
    parser.add_argument("--device-ttl", choices=(*DEVICE_TIMERS, 0), type=int)
    parser.add_argument("--retained-limit", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--trace", action="store_true")
    group.add_argument("--sweep", action="store_true")
    args = {k: v for k, v in vars(parser.parse_args()).items() if v is not None}
    matrix = args.pop("sweep")
    trace = args.pop("trace")
    if "loads_w" in args:
        args["loads_w"] = tuple(args["loads_w"])
    if matrix and ("source" in args or "fault" in args):
        parser.error("The sweep selects both source and fault")
    if matrix:
        # Validate the shared outage window before expanding the individual cases.
        args["fault"] = "cerbo"
    try:
        case = Emergency(**args)
        result = list(sweep(case)) if matrix else simulate(case, trace)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, allow_nan=False, indent=None if trace else 2))


if __name__ == "__main__":
    main()
