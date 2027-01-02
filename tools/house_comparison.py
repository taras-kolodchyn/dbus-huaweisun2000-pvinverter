"""Paired grid-only sensitivity study from one local Shadow recording."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import deque
from dataclasses import replace
from itertools import product
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from house_profile import Point
    from simulation_types import Phases, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from energy_totals import Totals  # noqa: E402
from house_twin import HOUSE  # noqa: E402
from house_profile import Capture, CHARGE_W, DISCHARGE_W, PV_RATING_W  # noqa: E402
from house_dispatch import Schedule, dispatch  # noqa: E402
from ess_feedback import Feedback, VEBus, grid_import  # noqa: E402
from quattro_balance import DC_V, CAPACITY_WS, ETA, QuattroBank, PHASES  # noqa: E402
from shadow_daily import trial_windows  # noqa: E402
from ess_model_config import ModelConfig, PlannerConfig, PlantConfig  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel  # noqa: E402


def input_targets(grid_targets: Phases, pv: float, position: int) -> Phases:
    """AC-In PV is upstream of the VE.Bus input sensors."""
    if position not in (1, 2):
        raise ValueError("Unknown PV position")
    return tuple(w + (pv / 3 if position == 2 else 0) for w in grid_targets)


class GridCase:
    """One bank and one command history, reset only at capture boundaries."""

    history: deque[Phases] | None
    low: float
    high: float
    peak: float
    pending: Phases | None
    energy: Totals

    def __init__(
        self,
        position: int,
        mode: int,
        gradient: float,
        floor: float,
        schedule: Schedule | None,
        mppt: bool,
        *,
        profile: Row | None = None,
    ) -> None:
        self.position, self.mode, self.gradient = position, mode, gradient
        self.floor, self.schedule, self.mppt = floor, schedule, mppt
        self.set_response(profile)
        self.energy = Totals()
        self.seconds = self.segments = self.commands = 0
        self.error = self.peak = 0
        self.low, self.high = 100, 0

    def set_response(self, profile: Row | None) -> None:
        """Discard old demand on a policy change, retaining the bank's energy."""
        if profile is not None and self.schedule is not None:
            raise ValueError("Cannot apply a fitted margin to a schedule")
        self.profile = profile
        self.pending = None
        delay = profile["delay_s"] if profile else None
        self.history = deque(maxlen=1 + delay) if delay is not None else None

    def start(self, x: Point) -> None:
        self.segments += 1
        self.set_response(self.profile)
        self.bank = QuattroBank(x.soc)
        self.low = min(self.low, x.soc)
        self.high = max(self.high, x.soc)
        self.model = PowerLimitModel(
            ModelConfig(
                plant=PlantConfig(
                    available=x.pv,
                    gradient=self.gradient,
                    retained_limit=True,
                    device_ttl=HOUSE["assumed_timer_s"],
                    response_delay=2,
                ),
                planner=PlannerConfig(rise_hold="placement"),
            )
        )

    def observe(
        self,
        x: Point,
        t: int,
        pv: float,
        available: float,
        *,
        previous_input: Phases | None = None,
    ) -> Feedback:
        bank = self.bank
        charge = min(CHARGE_W, x.charge, max(0, CAPACITY_WS - bank.energy_ws))
        discharge = min(
            DISCHARGE_W, max(0, bank.energy_ws - CAPACITY_WS * self.floor / 100)
        )
        margin = self.profile["margin_w"] if self.profile else HOUSE["input_margin_w"]
        targets: Phases = ((x.target + margin) / 3,) * 3
        if self.schedule:
            slot, remaining = self.schedule.at(x.time)
            _, targets, discharge = dispatch(
                x, bank.energy_ws, slot, remaining, pv, charge, discharge
            )
        # Initialize each window in equilibrium. The unfitted model holds
        # targets for one tick. BMS limits always apply immediately.
        demand = input_targets(targets, pv, self.position)
        if previous_input is not None:
            # Replay the previous VE.Bus input as a held setpoint. It is
            # already on the sensor side of any upstream PV. The bank still
            # sees current loads, MPPT and instantaneous BMS bounds.
            if self.schedule:
                raise ValueError("Cannot combine a previous input with a schedule")
            targets = previous_input
            self.pending = None
            if self.history is not None:
                self.history.clear()
        elif self.history is not None:
            # Delay converter demand only. Actual loads and BMS constraints
            # still reach the plant at the current tick, including at SOC limits.
            output = tuple(w - (pv / 3 if self.position == 1 else 0) for w in x.loads)
            self.history.append(tuple(w - v for w, v in zip(output, demand)))
            targets = tuple(w - v for w, v in zip(output, self.history[0]))
        else:
            targets = self.pending or demand
            self.pending = demand
        for path, w in zip(PHASES, targets):
            bank.receive(t, path, w)
        soc = bank.soc
        flow = bank.step(
            t,
            self.mode,
            self.position,
            x.loads,
            pv,
            ccl=charge / DC_V,
            dcl=discharge / DC_V,
            mppt=x.mppt,
            eta=(self.profile["eta"] or ETA) if self.profile else ETA,
        )
        ve = VEBus(
            t,
            1,
            flow.active_in,
            flow.output,
            targets,
            bank.discharge_limit,
            bank.charge_limit,
            x.mppt,
            bank.priority,
        )
        self.flow = flow
        return Feedback(
            t,
            self.position,
            self.mode,
            pv,
            available,
            flow.grid,
            flow.battery,
            x.target,
            True,
            bank.active,
            ve,
            soc,
        )

    def step(self, x: Point) -> None:
        if not self.mppt:
            # Isolate the MPPT contribution at the same recorded battery ceiling.
            x = replace(x, mppt=0)
        if x.start:
            self.start(x)
        model = self.model
        t = model.second + 1
        if t % HOUSE["request_period_s"] == 1:
            # The same synthetic request rule is used for both positions.
            room = max(0, self.bank.charge_limit - x.mppt)
            proposal = grid_import(self.mode, x.loads) + room - x.target
            model.request(int(max(0, min(PV_RATING_W, proposal))))
        model.step(available=x.pv, sample_site=lambda *args: self.observe(x, *args))
        assert model.pv is not None
        pv = model.pv["/Ac/Power"]
        flow = self.flow
        outside = self.profile["upstream_w"] if self.profile else x.outside
        grid = tuple(a + b for a, b in zip(flow.grid, outside))
        net = sum(grid)
        error = (
            net
            + pv
            + flow.mppt
            - sum(x.loads)
            - sum(outside)
            - flow.loss
            - flow.battery
        )
        if abs(error) > 1e-5 or not 0 <= pv <= x.pv:
            raise ArithmeticError("Unbalanced home tick")
        self.seconds += 1
        self.commands += int(model.paths[DIAG + "CommandWatts"] is not None)
        self.error = max(self.error, abs(error))
        self.peak = max(self.peak, -net)
        self.low = min(self.low, self.bank.soc)
        self.high = max(self.high, self.bank.soc)
        self.energy.add(
            dict(
                pv=pv,
                curtailed=x.pv - pv,
                mppt=flow.mppt,
                grid_import=max(0, net),
                export=max(0, -net),
                export_without_residual=max(0, -sum(flow.grid)),
                phase_export=sum(max(0, -w) for w in grid),
                loss=flow.loss,
                charge=max(0, flow.battery),
                discharge=max(0, -flow.battery),
            )
        )

    def report(self) -> Row:
        return dict(
            position=self.position,
            mode=self.mode,
            gradient=self.gradient,
            dispatch="soc-schedule" if self.schedule else "grid-target",
            mppt_enabled=self.mppt,
            seconds=self.seconds,
            segments=self.segments,
            commands=self.commands,
            max_balance_error_w=self.error,
            peak_export_w=self.peak,
            soc_min=self.low,
            soc_max=self.high,
            **{k + "_wh": round(v / 3600, 6) for k, v in self.energy.items()},
        )


def energy(grid: float, battery: float) -> Row:
    return dict(
        grid_import=max(0, grid),
        export=max(0, -grid),
        charge=max(0, battery),
        discharge=max(0, -battery),
    )


def wh(totals: Totals) -> Row:
    return {k: round(w / 3600, 5) for k, w in totals.items()}


class ExportErrors:
    """Compare outward power at each tick, including errors that cancel in Wh."""

    false_pairs: set[float]
    missed_pairs: set[float]
    missed: float
    false: float
    matched: float
    difference: float

    def __init__(self) -> None:
        self.missed_s = self.false_s = 0
        self.false_pairs = set()
        self.missed_pairs = set()
        self.missed = self.false = self.matched = self.difference = 0

    def add(self, observed: float, modeled: float, stamp: float) -> None:
        actual = max(0, -observed)
        predicted = max(0, -modeled)
        if actual and not predicted:
            self.missed_s += 1
            self.missed_pairs.add(stamp)
            self.missed += actual
        if predicted and not actual:
            self.false_s += 1
            self.false_pairs.add(stamp)
            self.false += predicted
        self.matched += min(actual, predicted)
        self.difference += abs(actual - predicted)

    def report(self) -> Row:
        return dict(
            missed_export_pairs=len(self.missed_pairs),
            false_export_pairs=len(self.false_pairs),
            missed_export_s=self.missed_s,
            missed_export_wh=round(self.missed / 3600, 5),
            false_export_s=self.false_s,
            false_export_wh=round(self.false / 3600, 5),
            matched_export_wh=round(self.matched / 3600, 5),
            absolute_export_error_wh=round(self.difference / 3600, 5),
        )


class GridReplay:
    """Score the recorded placement only, independently of synthetic PV requests."""

    referenced: set[float]
    totals: Totals
    errors: Totals
    case: GridCase | None
    context: tuple[object, ...] | None
    maximum: float

    def __init__(
        self,
        floor: float,
        profile: Row | None = None,
        *,
        guard: bool = False,
        rolling: bool = False,
    ) -> None:
        self.floor = floor
        self.profile = profile
        self.guard = guard
        self.rolling = rolling
        self.case = self.context = None
        self.seconds = self.reference_s = 0
        self.referenced = set()
        self.totals = Totals()
        self.errors = Totals()
        self.maximum = 0
        self.export = ExportErrors()
        self.persistence = ExportErrors()

    def step(self, x: Point, *, restart: bool = False) -> float:
        assert x.measured_grid is not None and x.measured_battery is not None
        assert x.hub_mode is not None and x.pair_time is not None
        # Suppress current answers before creating or stepping the plant.
        site = replace(
            x,
            measured_grid=None,
            measured_battery=None,
            ac_flow=None,
            outside=(0, 0, 0),
            reference=None,
        )
        context = x.position, x.hub_mode, x.dess_active, x.target
        selected = self.profile
        if self.guard and selected:
            lo, hi = selected["soc_range"]
            if not lo <= x.soc <= hi:
                selected = None
        if restart or x.start or self.context != context or self.case is None:
            self.context = context
            self.case = GridCase(
                x.position, x.hub_mode, 0.5, self.floor, None, True, profile=selected
            )
            self.case.start(site)
        elif self.case.profile is not selected:
            self.case.set_response(selected)
        prior = x.reference if self.rolling else None
        # Observed PV is already realized. Apply no second, hypothetical cap.
        self.case.observe(
            site,
            self.seconds,
            x.pv,
            x.pv,
            previous_input=prior.active_in if prior else None,
        )
        flow = self.case.flow
        upstream: float = sum(selected["upstream_w"]) if selected else 0
        if prior is not None:
            upstream = prior.upstream_w
            self.reference_s += 1
            self.referenced.add(x.pair_time)
        grid = sum(flow.grid) + upstream
        if abs(grid) < 1e-6:
            grid = 0
        self.seconds += 1
        self.totals.add(energy(grid, flow.battery))
        self.export.add(x.measured_grid, grid, x.pair_time)
        if self.rolling:
            # The comparison holds the prior meter value, with the same fallback.
            self.persistence.add(
                x.measured_grid, prior.grid_w if prior else grid, x.pair_time
            )
        self.errors["grid"] += abs(grid - x.measured_grid)
        self.errors["battery"] += abs(flow.battery - x.measured_battery)
        self.maximum = max(self.maximum, abs(flow.error))
        return grid

    def report(self) -> Row | None:
        if not self.seconds:
            return None
        result = dict(
            energy_wh=wh(self.totals),
            **self.export.report(),
            max_balance_error_w=self.maximum,
            grid_mae_w=round(self.errors["grid"] / self.seconds, 3),
            battery_mae_w=round(self.errors["battery"] / self.seconds, 3),
        )
        if self.rolling:
            result.update(
                reference_s=self.reference_s,
                reference_pairs=len(self.referenced),
                fallback_s=self.seconds - self.reference_s,
                persistence=self.persistence.report(),
            )
        return result


def compare(
    points: Iterable[Point],
    floor: float,
    schedule: Schedule | None,
    *,
    recorded: GridReplay | None = None,
) -> list[Row]:
    if not 20 <= floor <= 100:
        raise ValueError("Invalid SOC floor")
    runs = [
        GridCase(pos, mode, gradient, floor, plan, mppt)
        for pos, mode, gradient, plan, mppt in product(
            (1, 2),
            (1, 2),
            (0.5, 5),
            (None, schedule) if schedule else (None,),
            (False, True),
        )
    ]
    prev = None
    for x in points:
        if not x.grid or (
            not x.start
            and (
                prev is None
                or x.position != prev.position
                or abs(x.time - prev.time - 1) > 1e-6
            )
        ):
            raise ValueError("Missing grid segment boundary")
        if recorded is not None:
            recorded.step(x)
        for run in runs:
            run.step(x)
        prev = x
    return [r.report() for r in runs] if prev else []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--trial-dir", type=Path)
    parser.add_argument("--soc-floor", type=int, default=20)
    parser.add_argument(
        "--dess", type=Path, help="Scenario schedule in UTC, not VRM history"
    )
    args = parser.parse_args()
    try:
        plan = Schedule.read(args.dess, args.soc_floor) if args.dess else None
        opener = gzip.open if args.capture.suffix == ".gz" else open
        with opener(args.capture, "rt", encoding="utf-8") as file:
            profile = Capture(file, trial_windows(args.trial_dir))
            recorded = GridReplay(args.soc_floor, rolling=True)
            cases = compare(profile, args.soc_floor, plan, recorded=recorded)
        print(
            json.dumps(
                dict(
                    input=profile.report(),
                    soc_floor=args.soc_floor,
                    timer_assumed_s=HOUSE["assumed_timer_s"],
                    response_delay_s=2,
                    setpoint_delay_s=1,
                    input_margin_w=HOUSE["input_margin_w"],
                    request_period_s=HOUSE["request_period_s"],
                    residual="meter scoring only",
                    initial_state="reset to recorded SOC per segment",
                    policy="grid-only placement, synthetic proposals",
                    schedule_utc=[vars(slot) for slot in plan.slots] if plan else None,
                    rolling=recorded.report(),
                    cases=cases,
                ),
                indent=2,
                allow_nan=False,
            )
        )
    except (ValueError, ArithmeticError, OSError, EOFError, zlib.error) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
