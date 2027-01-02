"""Replay extended GX JSON lines offline. No D-Bus or Modbus client."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import Counter
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from typing import TextIO
    from simulation_types import Row, ShadowSample, Windows

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

from dbus_huaweisun2000_pvinverter import power_shadow as pv_model  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_reader import FIELDS  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow  # noqa: E402
from simulate_venus_ess import DEVICE_TIMERS as DEVICE_TIMERS, Supervisor  # noqa: E402
from shadow_quality import Quality, number as number  # noqa: E402
from shadow_dynamics import Dynamics, GridRun  # noqa: E402
from shadow_daily import DayReport, daily_table, trial_windows  # noqa: E402


def inputs(record: Row) -> ShadowSample | None:
    """Validate the original pair separately from newer live inverter samples."""
    now = record["timestamp"]
    if "error" in record:
        if record["error"] != "bus-unavailable" or "pv" in record or "shadow" in record:
            raise ValueError("invalid outage record")
        return None
    pv, shadow = record["pv"], record["shadow"]
    gx = {k: shadow.get("Victron/" + k) for k in FIELDS}
    if any(v is not None and not number(v) for v in gx.values()):
        raise ValueError("invalid GX field")
    gx_time = shadow.get("Victron/GxTimestamp", shadow["Victron/LastUpdateTimestamp"])
    position = shadow["Victron/Position"]
    if not number(gx_time) or type(position) is not int or pv["Connected"] != 1:
        return None
    if shadow["Victron/State"] in ("inverter-lost", "idle", "error", "meter-disabled"):
        return None
    pair: Row = {"State": "meter-unavailable"}
    live = {"/" + k: v for k, v in pv.items()}
    stamp = pv["Diagnostics/LastUpdateTimestamp"]
    if pv_model.pv_problem(live, stamp, now):
        return None
    if gx["Source"] == 1:
        matched = _meter_pair(shadow, live, now, gx_time)
        if matched is None:
            return None
        stamp, pair = matched
    return stamp, live, pair, gx_time, gx, position


def _shed_load(pair: Row, gx: Row, shed: int) -> Row:
    pair = pair.copy()
    if pair["State"] == "active":
        pair["GridPower"] -= shed
        for i in (1, 2, 3):
            pair[f"L{i}/GridPower"] -= shed / 3
    for i in (1, 2, 3):
        k = f"L{i}/OutputPower"
        if gx[k] is not None:
            gx[k] -= shed / 3
    return pair


def _meter_pair(
    shadow: Row, live: Row, now: float, gx_time: float
) -> tuple[float, Row] | None:
    if shadow["State"] != "active":
        return None
    stamp = shadow["LastUpdateTimestamp"]
    if shadow["MaxPower"] != live["/Ac/MaxPower"]:
        return None
    live["/Ac/Power"] = shadow["Generation"]
    live["/Diagnostics/DeviceStatus"] = shadow["DeviceStatus"]
    if pv_model.pv_problem(live, stamp, now):
        return None
    meter = {"Type": 1, "State": "online", "LastUpdateTimestamp": stamp}
    for prefix in ("", "L1/", "L2/", "L3/"):
        flow = shadow[prefix + "GridPower"]
        if not number(flow):
            return None
        meter[prefix + "Power"] = -flow
    pair = pv_model.meter_only(meter)
    if pair["State"] != "meter-only":
        return None
    pair.update(State="active", Generation=live["/Ac/Power"])
    if any(
        k in shadow
        for k in (
            "PvStartTimestamp",
            "MeterTimestamp",
            "PairIssue",
            "Victron/GxTimestamp",
            "Victron/PairTimestamp",
        )
    ):
        # Reject torn snapshots rather than falling back to legacy times.
        start = shadow.get("PvStartTimestamp")
        if (
            not number(start)
            or shadow.get("PairIssue") is not None
            or not 0 < start <= now
            or not number(shadow.get("Victron/GxTimestamp"))
            or not 0 < gx_time <= now
            or type(shadow["Victron/LastUpdateTimestamp"]) is not int
            or int(gx_time) != shadow["Victron/LastUpdateTimestamp"]
            or not number(shadow.get("MeterTimestamp"))
            or not number(shadow.get("Victron/PairTimestamp"))
            or shadow.get("MeterTimestamp") != stamp
            or shadow.get("Victron/PairTimestamp") != stamp
            or abs(start - stamp) > pv_model.MAX_SKEW
            or pv_model.pv_problem(live, start, now)
        ):
            return None
        pair.update(PvStartTimestamp=start, MeterTimestamp=stamp)
        stamp = start
    return stamp, pair


class Strategy:
    """Recompute a GX strategy and count proposals with ideal 1 s readback."""

    covered: float
    budget_s: float
    battery_charge_ws: float
    battery_discharge_ws: float
    states: Counter[str]
    controller: Supervisor | None
    context: tuple[object, ...] | None
    precise_pair: Row | None
    last_stamp: float | None
    last_gx: float | None
    previous: tuple[float, Row] | None

    def __init__(self, mode: int | None, ttl: int) -> None:
        self.mode = mode
        self.ttl = ttl
        self.states = Counter()
        self.commands = self.renewals = 0
        self.covered = self.reduction_ws = self.pv_ws = self.mppt_ws = 0
        self.budget_ws = self.budget_s = self.zero_budget_s = 0
        self.battery_charge_ws = self.battery_discharge_ws = 0
        self.reset()

    def reset(self) -> None:
        self.model = VictronShadow()
        self.last_stamp = self.last_gx = self.previous = None
        self.precise_pair = None
        self.controller = None
        self.context = None
        self.target = None

    def command(self, now: float, row: Row, rating: int, fresh: bool) -> list[Row]:
        context = (row["State"], row["Position"], row["ActiveInput"], rating)
        if context != self.context:
            self.controller = Supervisor("offline", rating, rating, 3, self.ttl)
            self.context = context
            self.origin = now
            self.second = -1
            self.readback = rating
            self.previous = None
            fresh = True
        # Count proposals from the instantaneous target. Applying the planner
        # to the held limit would delay increases twice.
        end = round(now - self.origin)
        commands = []
        for tick in range(self.second + 1, end + 1):
            request = (
                row["Target"]
                if tick == end and (fresh or row["Target"] != self.target)
                else None
            )
            assert self.controller is not None
            plan = self.controller.tick(tick, request, self.readback, None)
            if plan.command_watts is not None:
                self.readback = plan.command_watts
                commands.append(
                    dict(
                        timestamp=self.origin + tick,
                        watts=self.readback,
                        reason=plan.state,
                    )
                )
                self.commands += 1
                self.renewals += int(plan.state == "renew")
        if end > self.second:
            self.second = end
            self.target = row["Target"]
        return commands

    def step(self, now: float, sample: ShadowSample | None, shed: int) -> Row:
        if sample is None:
            self.reset()
            self.states["unavailable"] += 1
            return {"State": "unavailable"}
        stamp, pv, pair, gx_time, gx, position = sample
        issue = self._pair_issue(stamp, gx_time, pair)
        if issue:
            self.reset()
            self.states[issue] += 1
            return {"State": issue}
        gx = gx.copy()
        if self.mode is not None and gx["Hub4Mode"] in (1, 2):
            gx["Hub4Mode"] = self.mode
        if shed:
            # Counterfactual removal of a known, balanced load, other flows fixed.
            pair = _shed_load(pair, gx, shed)
        fresh = stamp != self.last_stamp
        if fresh:
            self.model.observe(stamp, pv, None, pair)
        self.last_stamp, self.last_gx = stamp, gx_time
        row = self.model.evaluate(now, (gx_time, gx), position)
        self.states[row["State"]] += 1
        if self.mode is None:
            return row
        if row["Limit"] is None:
            self.context = self.previous = None
            return row
        row["Commands"] = self.command(now, row, int(pv["/Ac/MaxPower"]), fresh)
        self._record_interval(now, row)
        return row

    def _record_interval(self, now: float, row: Row) -> None:
        row["IntervalSeconds"] = 0
        if self.previous is not None:
            earlier, prev = self.previous
            dt = now - earlier
            row["IntervalSeconds"] = dt
            self.covered += dt
            self.reduction_ws += prev["Reduction"] * dt
            self.pv_ws += prev["Generation"] * dt
            if prev["ChargeBudget"] is not None:
                self.budget_ws += prev["ChargeBudget"] * dt
                self.budget_s += dt
                self.zero_budget_s += dt * (prev["ChargeBudget"] == 0)
            if prev["BatteryPower"] is not None:
                self.battery_charge_ws += max(0, prev["BatteryPower"]) * dt
                self.battery_discharge_ws += max(0, -prev["BatteryPower"]) * dt
            if prev["MpptPower"] is not None:
                self.mppt_ws += prev["MpptPower"] * dt
        self.previous = (now, row)

    def _pair_issue(self, stamp: float, gx_time: float, pair: Row) -> str | None:
        if (self.last_stamp is not None and stamp < self.last_stamp) or (
            self.last_gx is not None and gx_time < self.last_gx
        ):
            return "out-of-order"
        if self.precise_pair is not None and pair.get("MeterTimestamp") is not None:
            if (stamp == self.last_stamp and pair != self.precise_pair) or (
                self.last_stamp is not None
                and stamp > self.last_stamp
                and pair["MeterTimestamp"] <= self.precise_pair["MeterTimestamp"]
            ):
                return "pair-conflict"
        self.precise_pair = pair if pair.get("MeterTimestamp") is not None else None
        return None

    def report(self) -> Row:
        return dict(
            states=dict(self.states),
            covered_s=round(self.covered, 3),
            commands=self.commands,
            renewals=self.renewals,
            pv_wh=round(self.pv_ws / 3600, 4),
            curtailed_wh=round(self.reduction_ws / 3600, 4),
            mppt_wh=round(self.mppt_ws / 3600, 4),
            battery_charge_wh=round(self.battery_charge_ws / 3600, 4),
            battery_discharge_wh=round(self.battery_discharge_ws / 3600, 4),
            zero_charge_budget_s=round(self.zero_budget_s, 3),
            mean_charge_budget_w=(
                round(self.budget_ws / self.budget_s, 2) if self.budget_s else None
            ),
        )


def replay(
    lines: Iterable[str],
    ttl: int = 10,
    pump_w: int = 0,
    trace: TextIO | None = None,
    *,
    dynamics: Dynamics | None = None,
    daily: Dynamics | None = None,
    windows: Windows = (),
) -> Row:
    _validate_settings(pump_w, ttl)
    models = _ReplayModels(ttl, pump_w, dynamics, daily, windows)
    first = last = None
    gaps = 0
    common_s = delta_ws = previous_delta = 0
    for index, line in enumerate(lines, 1):
        try:
            data, now = _parse_record(line, last)
            if first is None:
                first = now
            gap = last is not None and now - last > 5
            gaps += int(gap)
            output = models.step(data, now, last, gap)
            total, phase = output["total"], output["per_phase"]
            common = min(
                total.get("IntervalSeconds", 0), phase.get("IntervalSeconds", 0)
            )
            common_s += common
            delta_ws += common * previous_delta
            previous_delta = (phase.get("Reduction") or 0) - (
                total.get("Reduction") or 0
            )
            if trace is not None:
                print(
                    json.dumps(dict(timestamp=now, **output), allow_nan=False),
                    file=trace,
                )
            last = now
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as e:
            raise ValueError(f"Invalid capture at line {index} ({e})") from e
    if last is None or first is None:
        raise ValueError("Empty capture")
    results = {name: model.report() for (name, _), model in models.strategies.items()}
    report = dict(
        quality=models.quality.report(),
        samples=index,
        duration_s=round(last - first, 3),
        gaps=gaps,
        timer_s=ttl,
        assumed_pump_w=pump_w,
        strategies=results,
        compared_s=round(common_s, 3),
        extra_per_phase_wh=round(delta_ws / 3600, 4) if common_s else None,
    )
    if models.runs and dynamics is not None:
        report["dynamics"] = dict(
            settings=asdict(dynamics),
            grid={
                name: [case.report() for case in cases]
                for (name, _), cases in models.runs.items()
            },
        )
    if models.day:
        report["daily"] = models.day.report()
    return report


def _validate_settings(pump_w: int, ttl: int) -> None:
    if type(pump_w) is not int or pump_w < 0 or pump_w > 100000:
        raise ValueError("Expected a balanced load of 0..100000 W")
    if ttl not in DEVICE_TIMERS:
        raise ValueError("Invalid device timer")


class _ReplayModels:
    """Advance every policy on the same sample, isolating trial windows."""

    def __init__(
        self,
        ttl: int,
        pump_w: int,
        dynamics: Dynamics | None,
        daily: Dynamics | None,
        windows: Windows,
    ) -> None:
        self.strategies = _strategies(ttl, pump_w)
        self.quality = Quality()
        self.day = DayReport(daily, ttl, windows) if daily is not None else None
        self.native = Strategy(None, ttl)
        self.runs: dict[tuple[str, int], list[GridRun]] = {}
        if dynamics is not None:
            self.runs = {
                key: [
                    GridRun(dynamics, gradient, guarded, ttl)
                    for gradient in dynamics.gradients
                    for guarded in (False, True)
                ]
                for key in self.strategies
            }

    def step(
        self, data: Row, now: float, last: float | None, gap: bool
    ) -> dict[str, Row]:
        if gap:
            self.native.reset()
            for model in self.strategies.values():
                model.reset()
        sample = inputs(data)
        native_row = self.native.step(now, sample, 0)
        trial = self.day is not None and self.day.excluded(now, last, sample)
        if trial:
            sample = None
        output = {
            name: model.step(now, sample, shed)
            for (name, shed), model in self.strategies.items()
        }
        self.quality.add(data, native_row, gap)
        if self.day:
            self.day.add(data, sample, output, trial, gap)
        for (name, shed), cases in self.runs.items():
            for case in cases:
                case.step(now, sample, output[name], shed)
        return output


def _strategies(ttl: int, pump_w: int) -> dict[tuple[str, int], Strategy]:
    strategies = {("total", 0): Strategy(1, ttl), ("per_phase", 0): Strategy(2, ttl)}
    if pump_w:
        strategies.update(
            {
                ("total_without_pump", pump_w): Strategy(1, ttl),
                ("per_phase_without_pump", pump_w): Strategy(2, ttl),
            }
        )
    return strategies


def _parse_record(line: str, last: float | None) -> tuple[Row, float]:
    data = json.loads(line)
    now = data["timestamp"]
    if type(data["version"]) is not int or data["version"] != 1:
        raise ValueError("unknown capture version")
    if not number(now) or now <= 0 or (last is not None and now <= last):
        raise ValueError("expected increasing capture timestamps")
    return data, now


def add_dynamics_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gradients",
        type=float,
        nargs="+",
        default=Dynamics.gradients,
        help="Rated percent per second (default 0.5 1 2 5)",
    )
    parser.add_argument(
        "--response-delay",
        type=float,
        default=Dynamics.response_delay,
        help="Assumed delay before AC power starts responding, seconds",
    )
    parser.add_argument(
        "--readback-delay",
        type=int,
        default=Dynamics.readback_delay,
        help="Register visibility delay, seconds",
    )
    parser.add_argument(
        "--deadband-w",
        type=int,
        default=Dynamics.deadband_w,
        help="Withhold small rises below this many watts",
    )


def dynamics_options(args: argparse.Namespace) -> Dynamics:
    return Dynamics(
        tuple(args.gradients), args.response_delay, args.readback_delay, args.deadband_w
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument(
        "--trace", type=Path, help="Write decisions as JSON lines to a new file"
    )
    parser.add_argument(
        "--pump-w",
        type=int,
        default=0,
        help="Also model removal of this constant balanced load",
    )
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS, default=10)
    parser.add_argument(
        "--table",
        action="store_true",
        help="Print the daily comparison as a Ukrainian Markdown table",
    )
    parser.add_argument(
        "--daily",
        action="store_true",
        help="Paired source-aware daily report at one gradient",
    )
    parser.add_argument(
        "--trial-dir",
        type=Path,
        help="Local controller.log directory to exclude actual trial sessions",
    )
    parser.add_argument(
        "--dynamics",
        action="store_true",
        help="Compare grid response with and without the rise guard",
    )
    add_dynamics_options(parser)
    args = parser.parse_args()
    try:
        if (args.table or args.trial_dir) and not args.daily:
            parser.error("--table and --trial-dir require --daily")
        if args.daily and (
            args.dynamics or args.pump_w or args.deadband_w != Dynamics.deadband_w
        ):
            parser.error(
                "Run --daily separately from pump, deadband and dynamics experiments"
            )
        if args.daily and args.gradients == Dynamics.gradients:
            args.gradients = (0.5,)
        if args.daily and len(args.gradients) != 1:
            parser.error("Select one gradient for --daily")
        settings = dynamics_options(args)
        if not args.daily and not args.dynamics and settings != Dynamics():
            parser.error("Use --dynamics with response settings")
        with ExitStack() as stack:
            opener = gzip.open if args.capture.suffix == ".gz" else open
            source = stack.enter_context(opener(args.capture, "rt", encoding="utf-8"))
            trace = (
                stack.enter_context(args.trace.open("x", encoding="utf-8"))
                if args.trace
                else None
            )
            result = replay(
                source,
                args.device_ttl,
                args.pump_w,
                trace,
                dynamics=settings if args.dynamics else None,
                daily=settings if args.daily else None,
                windows=trial_windows(args.trial_dir),
            )
        if args.table:
            print(daily_table(result, args.trial_dir is not None))
        else:
            print(json.dumps(result, indent=2, allow_nan=False))
    except (ValueError, OSError, EOFError, zlib.error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
