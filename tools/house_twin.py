"""Compare offline AC-Out policies on the same synthetic or captured home."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from typing import TextIO
    from house_profile import Point
    from quattro_balance import Flow
    from simulation_types import Phases, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from energy_totals import Totals  # noqa: E402
from house_profile import (  # noqa: E402
    Capture,
    CHARGE_W,
    DISCHARGE_W,
    PEAK_W,
    PV_RATING_W,
    DAY,
    synthetic,
)
from house_dispatch import Bill, Schedule, WEAR, dispatch  # noqa: E402
from shadow_daily import trial_windows  # noqa: E402
from ess_feedback import Feedback, VEBus, grid_import  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import balance, CAPACITY_WS, DC_V, DISCHARGE_A  # noqa: E402
from simulate_ac_coupling import INVERTER_W, PHASE_VA, NOMINAL_WH  # noqa: E402
from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, Supply, DIAG  # noqa: E402
from stress_grid_return import STRATEGIES  # noqa: E402

HOUSE: Row = dict(
    huawei_w=PV_RATING_W,
    synthetic_peak_w=PEAK_W,
    quattros=3,
    phase_va=PHASE_VA,
    phase_w=INVERTER_W,
    battery="Pylontech US5000",
    modules=16,
    nominal_wh=NOMINAL_WH,
    usable_wh=NOMINAL_WH * 95 // 100,
    reserve_soc=20,
    charge_w=CHARGE_W,
    discharge_w=DISCHARGE_W,
    modeled_position="AC-Out",
    request_period_s=5,
    input_margin_w=625,
    assumed_timer_s=90,
    retained_limit=True,
)


def house_supply(x: Point, flow: Flow, f: Feedback, charge: float) -> Supply:
    t, pv = f.second, f.pv
    evidence = Evidence(
        t,
        (t,) * 3,
        flow.grid,
        sum(flow.grid),
        sum(x.loads) - sum(flow.output),
        t,
        charge,
        int(sum(x.loads)),
        flow.mppt,
        min(charge, x.mppt) if f.ve is None or f.ve.priority == "mppt" else 0,
    )
    cap = max(0, int(pv + grid_import(f.mode, flow.grid) - x.target))
    return Supply(
        t,
        1 if x.grid else 240,
        1 if x.grid else 240,
        True,
        0,
        min(PV_RATING_W, cap),
        evidence,
        f,
    )


class Run:
    hours: dict[int, Totals]
    energy: Totals
    peaks: Totals
    reasons: Counter[str]
    low: float
    high: float
    initial: float | None
    model: PowerLimitModel | None

    def __init__(
        self,
        mode: int,
        policy: str,
        gradient: float,
        delay: int,
        floor: int = 20,
        schedule: Schedule | None = None,
        priority: str = "mppt",
    ) -> None:
        self.schedule = schedule
        self.priority = priority
        self.bill = Bill() if schedule else None
        self.floor = floor
        self.mode = mode
        self.policy = policy
        self.gradient = gradient
        self.delay = delay
        self.energy = Totals()
        self.hours = {}
        self.counts = Counter(
            segments=0, grid_s=0, island_s=0, commands=0, predictions=0
        )
        if policy in ("responsive", "anticipate"):
            self.counts["relaxed_s"] = 0
        if policy == "anticipate":
            self.counts.update(risk_s=0, predicted_stop_s=0, max_drop_estimate_w=0)
        self.peaks = Totals()
        self.reasons = Counter()
        self.low = 100
        self.high = 0
        self.initial = None
        self.model = None

    def start(self, x: Point) -> None:
        self.model = None
        self.soc = x.soc
        self.ws = self.soc * CAPACITY_WS / 100
        self.counts["segments"] += 1
        if self.initial is None:
            self.initial = x.soc
        self.low = min(self.low, x.soc)
        self.high = max(self.high, x.soc)

    def control(
        self,
        x: Point,
        flow: Flow,
        pv: float,
        charge: float,
        discharge: float,
        targets: Phases,
    ) -> int | None:
        model = self.model
        assert model is not None
        t = model.second + 1
        ve = VEBus(
            t,
            1,
            flow.active_in,
            flow.output,
            targets,
            discharge,
            charge,
            x.mppt,
            self.priority,
        )
        f = Feedback(
            t,
            1,
            self.mode,
            pv,
            x.pv if x.grid else 0,
            flow.grid,
            flow.battery,
            x.target,
            x.grid,
            x.grid,
            ve,
            self.soc,
        )
        supply = house_supply(x, flow, f, charge)
        assert supply.evidence is not None
        if x.grid and t % HOUSE["request_period_s"] == 1:
            # Common proposal schedule. Each simulated bank supplies its own CCL.
            model.request(
                min(
                    PV_RATING_W,
                    max(
                        0,
                        int(
                            grid_import(self.mode, x.loads)
                            + max(0, charge - supply.evidence.mppt_reserve)
                            - x.target
                        ),
                    ),
                )
            )
        model.step(supply=supply, available=x.pv if x.grid else 0)
        p = model.paths
        if p[DIAG + "Evidence"] != "valid":
            raise ValueError(
                f"Invalid modeled observation at {x.time}: {p[DIAG+'Evidence']}"
            )
        cmd: int | None = p[DIAG + "CommandWatts"]
        if cmd is not None:
            self.counts["commands"] += 1
            if cmd > p[DIAG + "ReadbackWatts"]:
                req = p[DIAG + "RequestWatts"]
                if (
                    not x.grid
                    or req is None
                    or cmd > min(req, p[DIAG + "RecoveryCapWatts"])
                ):
                    raise ValueError(f"Unrequested model rise at {x.time}")
        self.counts["predictions"] += int(model.prediction is not None)
        if self.policy in ("responsive", "anticipate"):
            assert model.adaptive is not None
            self.counts["relaxed_s"] += int(model.adaptive.relaxed)
        if self.policy == "anticipate":
            assert model.adaptive is not None and model.adaptive.risk is not None
            risk = model.adaptive.risk
            self.counts["risk_s"] += int(risk.margin > 0)
            self.counts["predicted_stop_s"] += int(risk.due)
            self.counts["max_drop_estimate_w"] = max(
                self.counts["max_drop_estimate_w"], risk.drop
            )
        if model.adaptive:
            self.reasons[p[DIAG + "ForecastReason"]] += 1
        return cmd

    def step(self, x: Point, trace: TextIO | None) -> None:
        self._prepare_model(x)
        # A simulated disconnection removes Huawei during the island interval.
        pv = min(x.pv, self.model.inverter.power) if x.grid and self.model else 0
        charge = min(CHARGE_W, x.charge, max(0, CAPACITY_WS - self.ws))
        discharge = min(
            DISCHARGE_W,
            DC_V * DISCHARGE_A,
            max(0, self.ws - CAPACITY_WS * self.floor / 100),
        )
        targets: Phases = (
            ((x.target + HOUSE["input_margin_w"]) / 3,) * 3 if x.grid else (0,) * 3
        )
        goal = None
        if self.schedule:
            slot, remaining = self.schedule.at(x.time)
            if x.grid:
                goal, targets, discharge = dispatch(
                    x, self.ws, slot, remaining, pv, charge, discharge
                )
        flow = balance(
            # With no shared grid, each converter must supply its own phase.
            self.mode if x.grid else 2,
            1,
            x.loads,
            pv,
            targets,
            discharge,
            charge=charge,
            mppt=x.mppt,
            priority=self.priority,
        )
        cmd = (
            self.control(x, flow, pv, charge, discharge, targets)
            if self.model
            else None
        )
        self.ws += flow.battery
        self.soc = 100 * self.ws / CAPACITY_WS
        self.low = min(self.low, self.soc)
        self.high = max(self.high, self.soc)
        self.counts["grid_s" if x.grid else "island_s"] += 1
        phases, net, error, watts = self._power_balance(x, flow, pv)
        if self.bill:
            self.bill.tick(x, slot, remaining, watts, self.soc, goal)
        self._record_energy(x, watts, net, flow, error)
        if trace is not None:
            p = self.model.paths if self.model else {}
            row = dict(
                time=x.time,
                mode=self.mode,
                policy=self.policy,
                segment=self.counts["segments"],
                loads=x.loads,
                outside=x.outside,
                available_w=x.pv,
                pv_w=pv,
                mppt_w=flow.mppt,
                battery_w=flow.battery,
                soc=self.soc,
                grid_w=phases if x.grid else None,
                observed_grid_w=x.measured_grid,
                observed_battery_w=x.measured_battery,
                command=cmd,
                reason=p.get(DIAG + "ForecastReason"),
                reserve_w=p.get(DIAG + "ReserveWatts"),
            )
            if self.bill:
                row.update(goal_dc_w=goal, target_soc=slot.target_soc)
            if self.policy == "anticipate":
                risk = (
                    self.model.adaptive.risk
                    if self.model and self.model.adaptive
                    else None
                )
                row.update(
                    drop_estimate_w=risk.drop if risk else 0,
                    predicted_stop=risk.due if risk else False,
                    risk_margin_w=risk.margin if risk else 0,
                )
            print(json.dumps(row, allow_nan=False), file=trace)

    def _record_energy(
        self, x: Point, watts: dict[str, float], net: float, flow: Flow, error: float
    ) -> None:
        self.energy.add(watts)
        hour = int(x.time // 3600) * 3600
        if hour not in self.hours:
            self.hours[hour] = Totals()
        bucket = self.hours[hour]
        bucket.add(watts)
        bucket["seconds"] += 1
        bucket["soc_end"] = self.soc
        for k, w in (
            ("export_peak_w", -net),
            ("import_peak_w", net),
            ("charge_peak_w", flow.battery),
            ("discharge_peak_w", -flow.battery),
            ("max_balance_error_w", abs(error)),
        ):
            self.peaks[k] = max(self.peaks[k], w)

    def _power_balance(
        self, x: Point, flow: Flow, pv: float
    ) -> tuple[Phases, float, float, dict[str, float]]:
        phases = (
            tuple(a + b for a, b in zip(flow.grid, x.outside)) if x.grid else (0,) * 3
        )
        net = sum(phases)
        unmet: float = 0
        excess: float = 0
        if not x.grid:
            unmet = sum(max(0, w) for w in flow.grid)
            excess = sum(max(0, -w) for w in flow.grid)
        error = (
            net
            + pv
            + flow.mppt
            + unmet
            - sum(x.loads)
            - sum(x.outside)
            - flow.loss
            - flow.battery
            - excess
        )
        if abs(error) > 1e-5:
            raise ValueError("Home AC/DC imbalance")
        watts = dict(
            pv_available=x.pv,
            pv=pv,
            curtailed=x.pv - pv if x.grid else 0,
            island_pv_off=x.pv if not x.grid else 0,
            mppt_available=x.mppt,
            mppt=flow.mppt,
            loads=sum(x.loads),
            outside=sum(x.outside),
            grid_import=max(0, net),
            export=max(0, -net),
            charge=max(0, flow.battery),
            discharge=max(0, -flow.battery),
            loss=flow.loss,
            unmet=unmet,
            excess=excess,
        )
        for i, w in enumerate(phases, 1):
            watts[f"l{i}_export"] = max(0, -w)
        return phases, net, error, watts

    def _prepare_model(self, x: Point) -> None:
        if x.start or self.initial is None:
            self.start(x)
        if x.grid and not x.pv:
            self.model = None
        elif self.model is None:
            self.model = PowerLimitModel(
                ModelConfig(
                    plant=PlantConfig(
                        available=x.pv if x.grid else 0,
                        gradient=self.gradient,
                        retained_limit=HOUSE["retained_limit"],
                        device_ttl=HOUSE["assumed_timer_s"],
                        response_delay=self.delay,
                    ),
                    policy=RecoveryPolicy.checked(
                        continuous_feedback=True,
                        forecast=self.policy
                        in ("forecast", "adaptive", "responsive", "anticipate"),
                        adaptive=self.policy
                        in ("reserve", "adaptive", "responsive", "anticipate"),
                        responsive=self.policy in ("responsive", "anticipate"),
                        anticipate=self.policy == "anticipate",
                    ),
                )
            )

    def report(self) -> Row:
        if self.initial is None:
            return dict(grid_s=0, island_s=0, segments=0, available=False)
        return dict(
            available=True,
            **(dict(dispatch=self.bill.report()) if self.bill else {}),
            **self.counts,
            **self.peaks,
            **{k + "_wh": round(v / 3600, 5) for k, v in self.energy.items()},
            soc_start=self.initial,
            soc_end=round(self.soc, 6),
            soc_min=round(self.low, 6),
            soc_max=round(self.high, 6),
            reasons=dict(self.reasons),
            hours=[
                dict(
                    start_s=t,
                    seconds=b["seconds"],
                    soc_end=round(b["soc_end"], 6),
                    **{k + "_wh": round(b[k] / 3600, 5) for k in self.energy},
                )
                for t, b in self.hours.items()
            ],
        )


def study(
    points: Iterable[Point],
    gradient: float = 0.5,
    delay: int = 2,
    trace: TextIO | None = None,
    *,
    responsive: bool = False,
    floor: int = 20,
    anticipate: bool = False,
    schedule: Schedule | None = None,
    priority: str = "mppt",
) -> Row:
    if type(floor) not in (int, float) or not 5 <= floor <= 100:
        raise ValueError("Expected a modeled SOC floor of 5 to 100 percent")
    policies: tuple[str, ...] = (
        (*STRATEGIES, "responsive") if responsive else STRATEGIES
    )
    if anticipate:
        policies = ("responsive", "anticipate")
    if priority not in ("mppt", "ac"):
        raise ValueError("Expected ac or mppt priority")
    if schedule and any(slot.target_soc < floor for slot in schedule.slots):
        raise ValueError("Target below discharge floor")
    runs = {
        mode: {
            name: Run(i, name, gradient, delay, floor, schedule, priority)
            for name in policies
        }
        for i, mode in enumerate(("total", "per_phase"), 1)
    }
    all_runs = [r for group in runs.values() for r in group.values()]

    last = None
    for x in points:
        if x.start:
            _match_ends(schedule, last, all_runs)
        for run in all_runs:
            run.step(x, trace)
        last = x.time
    _match_ends(schedule, last, all_runs)
    return {
        mode: {name: r.report() for name, r in group.items()}
        for mode, group in runs.items()
    }


def _match_ends(
    schedule: Schedule | None, last: float | None, all_runs: list[Run]
) -> None:
    if schedule and last is not None:
        price = schedule.at(last)[0].buy
        highest = max(r.ws for r in all_runs)
        for run in all_runs:
            assert run.bill is not None
            run.bill.match(highest - run.ws, price)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("capture", type=Path, nargs="?")
    source.add_argument("--synthetic", action="store_true")
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    parser.add_argument("--delay", type=int, choices=range(11), default=2)
    parser.add_argument("--trial-dir", type=Path)
    parser.add_argument("--trace", type=Path)
    policies = parser.add_mutually_exclusive_group()
    policies.add_argument("--responsive", action="store_true")
    policies.add_argument("--anticipate", action="store_true")
    parser.add_argument("--dess", type=Path)
    parser.add_argument("--priority", choices=("ac", "mppt"), default="mppt")
    parser.add_argument("--soc-floor", type=float, default=HOUSE["reserve_soc"])
    args = parser.parse_args()
    if args.synthetic and args.trial_dir:
        parser.error("A trial log requires a capture")
    try:
        with ExitStack() as stack:
            if args.capture:
                opener = gzip.open if args.capture.suffix == ".gz" else open
                lines = stack.enter_context(
                    opener(args.capture, "rt", encoding="utf-8")
                )
                points: Iterable[Point] = Capture(lines, trial_windows(args.trial_dir))
            else:
                points = synthetic()
            trace = (
                stack.enter_context(args.trace.open("x", encoding="utf-8"))
                if args.trace
                else None
            )
            schedule = Schedule.read(args.dess, args.soc_floor) if args.dess else None
            results = study(
                points,
                args.gradient,
                args.delay,
                trace,
                responsive=args.responsive,
                anticipate=args.anticipate,
                schedule=schedule,
                priority=args.priority,
                floor=args.soc_floor,
            )
            report = (
                points.report()
                if isinstance(points, Capture)
                else dict(source="synthetic", span_s=DAY, compared_s=DAY)
            )
            report["trial_log_supplied"] = bool(args.trial_dir)
            if schedule:
                report["dispatch_slots"] = [vars(s) for s in schedule.slots]
                report["wear_uah_kwh"] = WEAR
            if schedule or args.priority != "mppt":
                report["priority"] = args.priority
            print(
                json.dumps(
                    dict(
                        house=dict(HOUSE, reserve_soc=args.soc_floor),
                        input=report,
                        gradient_pct_s=args.gradient,
                        delay_s=args.delay,
                        results=results,
                    ),
                    allow_nan=False,
                    indent=2,
                )
            )
    except (ValueError, OSError, EOFError, zlib.error, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
