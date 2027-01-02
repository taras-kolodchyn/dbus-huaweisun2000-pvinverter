#!/usr/bin/env python3
"""Offline grid replay for a 30 kW Huawei with a five-second request cadence."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402
from write_budget import (  # noqa: E402
    RATING,
    RENEWAL_MS,
    SAMPLE_MS,
    BatterySample,
    WriteBudget,
)

from budget_plant import (  # noqa: E402
    conditions,
    _Plant,
    DISCHARGE_LIMIT,
    GRID_TARGET,
)
from reserve_policy import (  # noqa: E402
    SAMPLE_S,
    RISE_HOLD_S,
    STEP_W,
    MAX_EARLY_CUT_W,
    SMALL_RISE_W,
    EXTRA_HOLD_MS,
    floor_step,
    can_group,
    paired_limits,
    Plateau,
    plan_plateau,
    FallingRequests,
    CycleRecovery,
    ReservePriority,
)

__all__ = [
    "SAMPLE_S",
    "RISE_HOLD_S",
    "STEP_W",
    "MAX_EARLY_CUT_W",
    "SMALL_RISE_W",
    "EXTRA_HOLD_MS",
    "floor_step",
    "can_group",
    "paired_limits",
    "Plateau",
    "plan_plateau",
    "FallingRequests",
    "CycleRecovery",
    "ReservePriority",
    "conditions",
    "dispatch",
    "regressions",
    "replay",
    "run",
]

REVISION = "f8480a673beb7daa1aa75a939e904311f98c74b7"
REFERENCE_SHA256 = "7cae747fd52f5746a61fa79e06e1d0225478483921e1c4e77126fc3af1b1e655"
SCENARIOS = (
    "heat-pump",
    "clouds",
    "imbalance",
    "staircase",
    "cloudy-pump",
    "mixed-pulses",
)


def regressions(baseline: dict[str, Any], candidate: dict[str, Any]) -> list[str]:
    """Post-run acceptance only. Compare exact energy before rounding."""
    limits = (
        "export_ws",
        "peak_export_w",
        "writes",
        "hour_peak",
        "day_peak",
    )
    failed = [key for key in limits if candidate[key] > baseline[key]]
    for key in ("zero_load_peak_w", "load_drop_peak_w"):
        if key in baseline and candidate[key] > baseline[key]:
            failed.append(key)
    if candidate["cap_above_request_count"]:
        failed.append("cap_above_request_count")
    if candidate["discharge_ws"] >= baseline["discharge_ws"]:
        failed.append("discharge_ws")
    return failed


def reference_class(path: Path) -> Any:
    """Only accept the standalone, reviewed math module. No clone or download."""
    source = path.read_bytes()
    if sha256(source).hexdigest() != REFERENCE_SHA256:
        raise ValueError(f"Expected the unmodified kcbam limiter at {REVISION}")
    namespace: dict[str, Any] = {}
    exec(compile(source, "kcbam/power_limiter.py", "exec"), namespace)
    return namespace["PowerLimiter"]


def dispatch(
    budget: WriteBudget | None,
    now_ms: int,
    cap: int,
    wish: int,
    renew: bool,
    battery_aware: bool,
    sample: BatterySample | None,
) -> int | None:
    """Use a fresh decision for each rise. A refusal cannot suppress renewal."""
    if budget is None:
        return wish if wish != cap or renew else None
    # Clock ticks between observations can tighten or renew, never lift a cap.
    if not battery_aware or sample is not None or wish < cap:
        if budget.admit(now_ms, cap, wish, sample=sample):
            return wish
    if renew and budget.admit(now_ms, cap, cap, renew=True):
        return cap
    return None


class _ReplayController:
    """Limit decisions may use only observations since the last restart."""

    def __init__(
        self,
        budget: WriteBudget | None,
        rate: int,
        battery_aware: bool,
        optimize: bool,
        refine_cuts: bool,
        protect_zero: bool,
    ) -> None:
        self.budget = budget
        self.rate = rate
        self.battery_aware = battery_aware or optimize
        self.optimize = optimize
        self.refine_cuts = optimize and refine_cuts
        self.protect_zero = self.refine_cuts and protect_zero
        self.cycle_rises = self.grouped = self.early = 0
        self.held = self.paired = 0
        self._reset(RATING)

    def _reset(self, cap: int) -> None:
        # The candidate quantizes before the limiter to retain watt precision
        # on paired reductions without changing the hold or admission.
        self.limiter = PowerLimiter(
            RATING,
            step_watts=1 if self.refine_cuts else STEP_W,
            fallback_watts=cap,
            hold_seconds=RISE_HOLD_S,
        )
        self.falling = FallingRequests()
        self.recovery = CycleRecovery(self.rate)
        self.priority = ReservePriority(self.rate)
        self.peak_export = 0

    def restart(self, tick: int, checkpoint: Path | None, cap: int) -> None:
        if self.budget is not None:
            if checkpoint is None:
                raise ValueError("A budget restart needs a checkpoint path")
            self.budget.advance(tick * 1000)
            self.budget.save(checkpoint)
            self.budget = WriteBudget.resume(
                checkpoint, now_ms=tick * 1000, readback=cap
            )
        self.paired += self.falling.paired_cuts
        self.held += self.priority.held
        self._reset(cap)

    def _proposal(self, tick: int, sample: BatterySample) -> tuple[int, int | None]:
        cycle_cap = None
        conserve = False
        if self.optimize and self.budget is not None:
            self.budget.advance(sample.ms)
            cycle_cap = self.recovery.observe(sample, self.budget)
            conserve = self.budget.should_conserve() or cycle_cap is not None
        proposed = self.falling.filter(
            tick,
            sample.request,
            min(sample.limit, sample.output),
            self.rate,
            conserve=conserve,
        )
        self.grouped += int(proposed != sample.request)
        if cycle_cap is not None:
            proposed = min(proposed, cycle_cap)
        if self.refine_cuts:
            proposed = self.falling.refine(
                sample,
                proposed,
                self.rate,
                self.peak_export,
                conserve,
                protect_zero=self.protect_zero,
            )
        if self.protect_zero and self.budget is not None:
            plateau = self.recovery.plateau_limit(
                sample, conserve, self.peak_export, self.budget
            )
            if plateau is not None:
                proposed = plateau
        return proposed, cycle_cap

    def decide(
        self, tick: int, plant: _Plant, available: int, request: int | None
    ) -> int | None:
        now_ms = tick * 1000
        proposed = request
        sample = cycle_cap = None
        ceiling = RATING
        if self.battery_aware and request is not None:
            actual = min(available, plant.output)
            sample = BatterySample(
                ms=now_ms,
                limit=plant.cap,
                output=actual,
                available=available,
                discharge=min(DISCHARGE_LIMIT, max(0, request - actual)),
                request=request,
            )
            proposed, cycle_cap = self._proposal(tick, sample)
        elif self.protect_zero and request is None:
            cut = self.recovery.lead_cut(now_ms, plant.cap, plant.output, available)
            if cut is not None:
                ceiling = cut
                self.early += 1
        wish = self.limiter.update(tick, proposed, ceiling_watts=ceiling).limit_watts
        budget = self.budget
        if self.optimize and sample is not None and budget is not None:
            using_reserve = budget.utilization() >= 1 and not budget.reserve_pressure()
            wish = self.priority.filter(sample, wish, using_reserve)
        renew = (
            plant.last is not None
            and (tick - plant.last) * 1000 >= RENEWAL_MS
            and plant.cap < RATING
        )
        target = dispatch(
            budget, now_ms, plant.cap, wish, renew, self.battery_aware, sample
        )
        if target is not None and target > plant.cap and target == cycle_cap:
            self.cycle_rises += 1
        return target

    def scores(self, seconds: int) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if self.budget:
            self.budget.advance((seconds - 1) * 1000)
            result.update(self.budget.status())
        if self.battery_aware:
            result["grouped_cuts"] = self.grouped
        if self.optimize:
            result["reserve_holds"] = self.held + self.priority.held
            result["cycle_rises"] = self.cycle_rises
            result["paired_cuts"] = self.paired + self.falling.paired_cuts
            result["early_cuts"] = self.early
        return result


def _reference_limit(
    upstream: Any, tick: int, output: int, request: int | None
) -> int | None:
    if request is not None:
        upstream.request(request, tick)
    proposal = upstream.decide(tick, output)
    if proposal is None:
        return None
    target: int = round(upstream.watt(proposal.level))
    upstream.written(proposal.level, tick)
    return target


def replay(
    scenario: str,
    seconds: int,
    rate: int,
    budget: WriteBudget | None,
    reference: Any = None,
    restart_at: int | None = None,
    checkpoint: Path | None = None,
    *,
    battery_aware: bool = False,
    optimize: bool = False,
    refine_cuts: bool = True,
    protect_zero: bool = True,
) -> dict[str, Any]:
    if optimize and (budget is None or reference is not None):
        raise ValueError("Reserve optimization requires a local write budget")
    controller = _ReplayController(
        budget, rate, battery_aware, optimize, refine_cuts, protect_zero
    )
    upstream = reference(RATING) if reference else None
    plant = _Plant(conditions(scenario, 0)[0])
    for tick in range(seconds):
        if tick == restart_at:
            controller.restart(tick, checkpoint, plant.cap)
        available, demand = conditions(scenario, tick)
        request = max(0, demand - GRID_TARGET) if tick * 1000 % SAMPLE_MS == 0 else None
        target = (
            _reference_limit(upstream, tick, plant.output, request)
            if upstream
            else controller.decide(tick, plant, available, request)
        )
        plant.apply(tick, target, request)
        surplus = plant.respond(available, demand, rate)
        controller.peak_export = max(controller.peak_export, surplus)
    return {**plant.scores(), **controller.scores(seconds)}


def run(
    scenario: str,
    seconds: int = 28800,
    *,
    hourly: int = 120,
    daily: int = 720,
    recovery_percent: int = 50,
    rate: int = 1500,
    reference: Any = None,
    restart_at: int | None = None,
    checkpoint: Path | None = None,
) -> dict[str, Any]:
    if (
        scenario not in SCENARIOS
        or type(seconds) is not int
        or not 1 <= seconds <= 604800
        or (restart_at is None) != (checkpoint is None)
        or (
            restart_at is not None
            and (type(restart_at) is not int or not 0 < restart_at < seconds)
        )
        or type(rate) is not int
        or not 0 < rate <= RATING
    ):
        raise ValueError("Invalid simulation parameters")

    # Each policy restarts independently. Keep only the battery-aware journal.
    def comparisons(directory: Path | None) -> dict[str, Any]:
        return {
            name: replay(
                scenario,
                seconds,
                rate,
                WriteBudget(
                    hourly,
                    daily,
                    recovery_percent=0 if name == "adaptive" else recovery_percent,
                ),
                restart_at=restart_at,
                checkpoint=(
                    directory / f"{name}.json"
                    if directory is not None and name != "battery_aware"
                    else checkpoint
                ),
                battery_aware=name == "battery_aware",
                optimize=name in ("coarse", "paired", "candidate"),
                refine_cuts=name in ("paired", "candidate"),
                protect_zero=name == "candidate",
            )
            for name in ("adaptive", "battery_aware", "coarse", "paired", "candidate")
        }

    if restart_at is None:
        runs = comparisons(None)
    else:
        with TemporaryDirectory() as directory:
            runs = comparisons(Path(directory))
    result: dict[str, Any] = dict(
        scenario=scenario,
        seconds=seconds,
        rate_w_s=rate,
        hourly=hourly,
        daily=daily,
        recovery_percent=recovery_percent,
        unbudgeted=replay(scenario, seconds, rate, None, restart_at=restart_at),
        restart_at=restart_at,
        **runs,
    )
    for stats in runs.values():
        stats["extra_discharge_wh"] = round(
            stats["discharge_wh"] - result["unbudgeted"]["discharge_wh"], 3
        )
    # Preserve the previous winner even if an interrupted pair still
    # beats battery_aware but spends an extra command over the coarse run.
    coarse_failed = regressions(runs["battery_aware"], runs["coarse"])
    incumbent = "battery_aware" if coarse_failed else "coarse"
    paired_failed = regressions(runs[incumbent], runs["paired"])
    if not paired_failed:
        incumbent = "paired"
    failed = regressions(runs[incumbent], runs["candidate"])
    result["coarse_rejected_by"] = coarse_failed
    result["paired_rejected_by"] = paired_failed
    result["rejected_by"] = failed
    result["selected_policy"] = incumbent if failed else "candidate"
    result["optimized"] = result[result["selected_policy"]].copy()
    if reference:
        result["kcbam"] = replay(scenario, seconds, rate, None, reference)
        result["revision"] = REVISION
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=28800)
    parser.add_argument("--hourly", type=int, default=120)
    parser.add_argument("--daily", type=int, default=720)
    parser.add_argument(
        "--recovery-percent",
        type=int,
        default=50,
        help="Extra allowance for verified discharge (0–100%%, comparison only)",
    )
    parser.add_argument("--rate", type=int, default=1500)
    parser.add_argument("--reference", type=Path)
    parser.add_argument("--restart-at", type=int)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--scenario", choices=SCENARIOS)
    args = vars(parser.parse_args())
    selected = args.pop("scenario")
    if args["checkpoint"] is not None and (not selected or args["checkpoint"].exists()):
        parser.error("Use a new checkpoint path and select one scenario")
    try:
        if args["reference"]:
            args["reference"] = reference_class(args["reference"])
        cases = (selected,) if selected else SCENARIOS
        print(json.dumps([run(s, **args) for s in cases], indent=2))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
