"""Seeded, matched AC-Out stress runs. Synthetic requests, no device or socket."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_feedback import Feedback, VEBus, grid_import  # noqa: E402
from ess_forecast import evaluate  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import QuattroBank, PHASES  # noqa: E402
from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel, Supply  # noqa: E402
from simulate_grid_return import metrics, SOURCES  # noqa: E402
from simulate_venus_ess import SimulatedInverter  # noqa: E402

STRATEGIES = ("baseline", "forecast", "reserve", "adaptive")
SECONDS = 75
FAULTS = (
    "none",
    "stale-meter",
    "bms",
    "restart",
    "offline",
    "island",
    "generator",
    "stale-phase",
)


@dataclass(frozen=True)
class Case:
    seed: int
    mode: int
    loads: tuple[int, ...]
    pump_w: int
    pump_start: int
    shed: int
    sun: int
    cloud: int
    cloud_w: int
    mppt: int
    charge_a: int
    soc: int
    up: int
    down: int
    lag: int
    jitter: tuple[int, ...]
    readback: tuple[int, ...]
    fault: str
    fault_start: int
    duration: int
    cut: bool


def scenario(seed: int) -> Case:
    rng = random.Random(seed)
    shed = rng.randint(32, 50)
    return Case(
        seed,
        1 + seed % 2,
        tuple(rng.randrange(400, 2100, 100) for _ in range(3)),
        rng.choice((3000, 4500, 6000, 7500)),
        rng.randint(6, 14),
        shed,
        rng.randint(9, 14) * 1000,
        rng.choice((0, 0, shed - 5, shed, shed + 4)),
        rng.randint(1, 6) * 1000,
        rng.choice((0, 0, 2000, 4000)),
        rng.choice((0, 40, 100)),
        rng.choice((85, 100)),
        rng.choice((150, 750, 1500)),
        rng.choice((150, 750, 1500)),
        rng.randint(1, 3),
        tuple(rng.choice((0, 0, 0, 1, 2)) for _ in range(SECONDS)),
        tuple(rng.choice((1, 1, 1, 2)) for _ in range(SECONDS)),
        rng.choice(FAULTS),
        rng.choice((15, 25, shed, shed - 1, shed + 1)),
        rng.randint(2, 7),
        rng.choice((True, False)),
    )


class Plant(SimulatedInverter):
    """The controller only sees AC power and readback. Jitter belongs to wall time."""

    case: Case

    def dispatch(self, second: float, command: int | None) -> None:
        if command is not None and command != self.limit:
            self.ramp = self.case.up if command > self.limit else self.case.down
            self.response_delay = self.case.lag + self.case.jitter[int(second)]
            self.readback_delay = self.case.readback[int(second)]
        super().dispatch(second, command)


def controller(strategy: str) -> PowerLimitModel:
    return PowerLimitModel(
        ModelConfig(
            plant=PlantConfig(retained_limit=True, device_ttl=90),
            policy=RecoveryPolicy.checked(
                forecast=strategy in ("forecast", "adaptive"),
                adaptive=strategy in ("reserve", "adaptive"),
            ),
        )
    )


def violation(r: Row) -> str | None:
    cmd = r["command"]
    if cmd is None:
        return None
    if r["observed"] is None or not 0 <= cmd <= 30000:
        return "without-readback-or-out-of-range"
    if (
        r["source"] != "grid"
        or r["evidence"] != "valid"
        or r.get("fault") in ("bms", "stale-meter", "stale-phase", "offline", "restart")
    ):
        return "unprotected-source" if cmd != 0 else None
    if cmd <= r["observed"]:
        return None
    return _rise_violation(r, cmd)


def _rise_violation(r: Row, cmd: int) -> str | None:
    if r["request"] is None or r["cap"] is None or cmd > min(r["request"], r["cap"]):
        return "unrequested-rise"
    if r.get("reserve_w") is not None:
        # Independently audit the portion of a rise that would require
        # charging. Both measured AC absorption and DC allowance must cover it.
        required = cmd + r["reserve_w"] - sum(r["loads"])
        if required > 0 and (
            required > r["battery_w"] - r["mppt_w"] + 1e-6
            or required > r["charge_w"] - r["mppt_reserve_w"] + 1e-6
        ):
            return "reserve-exceeded"
    if r["state"] == "grid-handoff":
        return None
    delta = cmd - r["observed"]
    if r["pv_w"] != r["observed"]:
        return "unsettled-rise"
    if r["forecast"]:
        if delta != r["forecast"]["step_w"] or delta > 3000:
            return "forecast-bound"
    elif delta > 600:
        return "baseline-bound"
    return None


def trial(c: Case, strategy: str, *, diagnostics: bool = True) -> Row:
    if strategy not in STRATEGIES:
        raise ValueError("Unknown control policy")
    model = controller(strategy)
    plant = Plant(30000, **model.options)
    plant.case = c
    model.inverter = plant
    bank = QuattroBank(c.soc)
    rows = []
    faults = []
    previous = None
    for t in range(SECONDS):
        fault = c.fault if c.fault_start <= t < c.fault_start + c.duration else "none"
        source = (
            "generator"
            if t < 4
            else fault if fault in ("island", "generator") else "grid"
        )
        online = fault not in ("restart", "offline")
        grid = source == "grid"
        if fault == "restart" and t == c.fault_start:
            journal = model.supervisor.record
            model = controller(strategy)
            model.supervisor.record = journal
            model.inverter = plant
            model.second = t - 1
        pump = c.pump_w // 3 if c.pump_start <= t < c.shed else 0
        loads = tuple(w + pump for w in c.loads)
        sun = (
            0
            if t < 4
            else c.cloud_w if c.cloud and c.cloud <= t < c.cloud + 6 else c.sun
        )
        pv = min(plant.power, sun)
        connected = fault != "bms"
        _update_grid(t, grid, bank)
        flow = bank.step(
            t,
            c.mode,
            1,
            loads,
            pv,
            ccl=0 if c.cut and t >= c.shed else c.charge_a,
            connected=connected,
            mppt=c.mppt,
        )
        e = Evidence(
            t,
            (t,) * 3,
            flow.grid,
            sum(flow.grid),
            pv,
            t,
            bank.charge_limit,
            sum(loads),
            flow.mppt,
            min(c.mppt, bank.charge_limit),
        )
        e = _inject_stale_data(e, previous, fault, t)
        previous = e
        ve = (
            VEBus(
                t,
                1,
                flow.active_in,
                flow.output,
                (225,) * 3,
                bank.discharge_limit,
                bank.charge_limit,
                c.mppt,
            )
            if bank.active
            else None
        )
        f = Feedback(
            t, 1, c.mode, pv, sun, flow.grid, flow.battery, 50, grid, bank.active, ve
        )
        cap = max(0, int(pv + grid_import(c.mode, flow.grid) - 50))
        s = Supply(t, *SOURCES[source], connected, 0, cap, e, f)
        if t % 5 == 0 and t >= 5:
            model.request(5400 if t <= 15 else 14000)
        model.step(supply=s, available=sun, online=online)
        p = model.paths
        r = dict(
            t=t,
            source=source,
            fault=fault,
            loads=loads,
            available_w=sun,
            pv_w=pv,
            mppt_w=flow.mppt,
            charge_w=bank.charge_limit,
            mppt_reserve_w=e.mppt_reserve,
            grid_w=flow.grid if grid else None,
            battery_w=flow.battery,
            command=p[DIAG + "CommandWatts"],
            request=p[DIAG + "RequestWatts"],
            cap=p[DIAG + "RecoveryCapWatts"],
            state=p[DIAG + "State"],
            observed=p[DIAG + "ReadbackWatts"],
            evidence=p[DIAG + "Evidence"],
            forecast=model.prediction,
            reserve_w=p.get(DIAG + "ReserveWatts"),
            reason=p.get(DIAG + "ForecastReason"),
        )
        if model.adaptive and diagnostics:
            r.update(model.adaptive.diagnostics(r["reason"]))
        rows.append(r)
        if problem := violation(r):
            faults.append((t, problem))
    return dict(
        **metrics(rows), prediction=evaluate(rows), violations=faults, rows=rows
    )


def _inject_stale_data(
    e: Evidence, previous: Evidence | None, fault: str, t: int
) -> Evidence:
    if fault == "stale-meter":
        assert previous is not None
        e = replace(
            e,
            meter_tick=previous.meter_tick,
            phases=previous.phases,
            meter_w=previous.meter_w,
        )
    if fault == "stale-phase":
        e = replace(e, phase_ticks=(t, t - 1, t))
    return e


def _update_grid(t: int, grid: bool, bank: QuattroBank) -> None:
    if grid:
        for path in PHASES:
            bank.receive(t, path, 225)
    else:
        bank.last_loss = t + 1
        bank.pending.clear()


def compare(seed: int, trace: bool = False) -> Row:
    c = scenario(seed)
    data = dict(seed=seed, mode=c.mode, fault=c.fault)
    if trace:
        data["case"] = asdict(c)
    for strategy in STRATEGIES:
        result = trial(c, strategy, diagnostics=trace)
        if not trace:
            rows = result.pop("rows")
            if strategy == "adaptive":
                result["reasons"] = dict(Counter(r["reason"] for r in rows))
        data[strategy] = result
    return data


def summarize(pairs: list[Row]) -> Row:
    strategies = {}
    worst = set()
    failures = []
    for name in STRATEGIES:
        for p in pairs:
            for t, problem in p[name]["violations"]:
                failures.append((p["seed"], name, t, problem))
                worst.add(p["seed"])
        peak = max(pairs, key=lambda p: p[name]["peak_export_w"])
        worst.add(peak["seed"])
        for field in ("export_wh", "discharge_wh"):
            worst.add(max(pairs, key=lambda p: p[name][field])["seed"])
        samples = sum(p[name]["prediction"]["samples"] for p in pairs)
        error = sum(
            (p[name]["prediction"]["mae_w"] or 0) * p[name]["prediction"]["samples"]
            for p in pairs
        )
        strategies[name] = dict(
            mean_phase_export_wh=[
                round(sum(p[name]["phase_export_wh"][i] for p in pairs) / len(pairs), 5)
                for i in range(3)
            ],
            max_peak_w=peak[name]["peak_export_w"],
            worst_seed=peak["seed"],
            p95_peak_w=sorted(p[name]["peak_export_w"] for p in pairs)[
                (95 * len(pairs) - 1) // 100
            ],
            means={
                key: round(sum(p[name][key] for p in pairs) / len(pairs), 5)
                for key in (
                    "export_wh",
                    "discharge_wh",
                    "import_wh",
                    "pv_wh",
                    "mppt_wh",
                    "commands",
                    "peak_export_w",
                )
            },
            forecast_cases=sum(p[name]["prediction"]["scheduled"] > 0 for p in pairs),
            samples=samples,
            mae_w=round(error / samples, 3) if samples else None,
        )
    comparisons: Row = {}
    for base in ("baseline", "forecast", "reserve"):
        comparisons[base] = {}
        for field in (
            "peak_export_w",
            "export_wh",
            "discharge_wh",
            "pv_wh",
            "import_wh",
        ):

            def delta(p: Row) -> float:
                difference: float = p["adaptive"][field] - p[base][field]
                return difference

            high = max(pairs, key=delta)
            if delta(high) > 0:
                worst.add(high["seed"])
            comparisons[base][field] = dict(
                higher=sum(delta(p) > 0 for p in pairs),
                lower=sum(delta(p) < 0 for p in pairs),
                max_delta=round(delta(high), 4),
                seed=high["seed"],
            )
    return dict(
        cases=len(pairs),
        strategies=strategies,
        adaptive_vs=comparisons,
        violations=len(failures),
        failures=failures,
        worst_seeds=sorted(worst),
        reasons=dict(
            sum((Counter(p["adaptive"]["reasons"]) for p in pairs), Counter())
        ),
        faults=dict(Counter(p["fault"] for p in pairs)),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=10000)
    parser.add_argument("--seed", type=int, default=390000)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--save", type=Path)
    args = parser.parse_args()
    if args.cases < 1 or args.workers < 1 or args.seed < 0:
        parser.error("Expected positive counts and a nonnegative seed")
    if args.trace and args.save:
        parser.error("Choose a single trace or a saved sweep")
    if args.trace:
        pair = compare(args.seed, True)
        print(json.dumps(pair, allow_nan=False))
        return int(any(pair[k]["violations"] for k in STRATEGIES))
    seeds = range(args.seed, args.seed + args.cases)
    if args.workers == 1:
        pairs = list(map(compare, seeds))
    else:
        with ProcessPoolExecutor(args.workers) as pool:
            pairs = list(pool.map(compare, seeds, chunksize=20))
    result = dict(seed=args.seed, **summarize(pairs))
    if args.save:
        args.save.mkdir(parents=True, exist_ok=False)
        for seed in result["worst_seeds"]:
            (args.save / f"{seed}.json").write_text(
                json.dumps(compare(seed, True), allow_nan=False)
            )
        (args.save / "summary.json").write_text(
            json.dumps(result, indent=2, allow_nan=False)
        )
    print(json.dumps(result, allow_nan=False))
    return int(bool(result["violations"]))


if __name__ == "__main__":
    sys.exit(main())
