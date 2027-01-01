#!/usr/bin/env python3
"""Offline grid replay for a 30 kW Huawei with a five-second request cadence."""

import argparse
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402
from simulate_shadow_stability import site  # noqa: E402
from write_budget import (  # noqa: E402
    MIN_RECOVERY_W,
    RATING,
    RENEWAL_MS,
    SAMPLE_MS,
    BatterySample,
    WriteBudget,
)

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
DISCHARGE_LIMIT = 16000
GRID_TARGET = 50
SAMPLE_S = SAMPLE_MS // 1000
RISE_HOLD_S = 30
STEP_W = 300
MAX_EARLY_CUT_W = RATING // 10
SMALL_RISE_W = 2000
EXTRA_HOLD_MS = 2 * SAMPLE_MS


def floor_step(watts: int) -> int:
    return watts // STEP_W * STEP_W


def can_group(first: int, middle: int, low: int, rate: int) -> bool:
    """Bound the extra reduction using the actual coarse dispatch levels."""
    step = floor_step(middle) - floor_step(low)
    return (
        low >= STEP_W
        and 0 < step <= min(MAX_EARLY_CUT_W, rate * SAMPLE_S)
        and step <= floor_step(first) - floor_step(middle)
    )


def paired_limits(levels: list[int], rate: int, peak: int) -> tuple[int, int] | None:
    """Move rounding slack between two cuts on a previously observed descent."""
    if len(levels) != 5 or levels[-1] != 0:
        return None
    top, first, middle, low, _ = levels
    start, upper, lower = floor_step(top), floor_step(first), floor_step(low)
    # Keep another grid-target margin below the anticipated low request.
    offset = low - lower - GRID_TARGET
    high, bottom = upper - offset, lower + offset
    if (
        offset <= 0
        or not can_group(first, middle, low, rate)
        or high < middle
        or start <= upper
        or max(start - high, upper - lower, bottom) > rate * SAMPLE_S
    ):
        return None

    # Both trajectories settle before the next decision. Spend only
    # export already avoided within this descent, including the zero tail.
    old = new = start
    relief = avoided = 0
    for request, before, after in zip(
        levels[1:],
        (upper, lower, lower, 0),
        (high, bottom, bottom, 0),
        strict=True,
    ):
        demand = request + GRID_TARGET if request else 0
        for _ in range(SAMPLE_S):
            old = max(old - rate, before)
            new = max(new - rate, after)
            avoided += max(0, old - demand) - max(0, new - demand)
            if avoided < 0 or new - demand > peak:
                return None
            relief += min(DISCHARGE_LIMIT, max(0, request - old))
            relief -= min(DISCHARGE_LIMIT, max(0, request - new))
    return (high, bottom) if relief > 0 else None


@dataclass(frozen=True)
class Plateau:
    """One possible rise and the time of an already expected nonzero cut."""

    request: int
    limit: int
    cut: int
    cut_ms: int


def plan_plateau(cycle: list[int], now_ms: int, rate: int, peak: int) -> Plateau | None:
    """Check a learned cycle against paired cuts before proposing a finer rise."""
    if not cycle or not cycle[0] or cycle[-1] or len(cycle) * SAMPLE_MS > RENEWAL_MS:
        return None
    top = cycle[0]
    drop = next(i for i, value in enumerate(cycle) if value != top)
    levels = [top, *cycle[drop : cycle.index(0)], 0]
    if any(a <= b for a, b in zip(levels, levels[1:])):
        return None
    pair = paired_limits(levels, rate, peak)
    if pair is None:
        return None
    first, low = pair
    full, raised = floor_step(top), top - GRID_TARGET
    bottom = floor_step(levels[3])
    seconds = drop * SAMPLE_S - RISE_HOLD_S
    # Lead by just one response tick. Bound both the observed load step
    # and the corresponding AC change before the next measurement.
    if (
        not full < raised <= DISCHARGE_LIMIT
        or max(top - levels[1], rate) > MAX_EARLY_CUT_W
        or (seconds - 1) * rate < raised
        or low <= rate
    ):
        return None

    # The plateau must pay for the earlier cut and the lower final cap.
    # Compare every second, including the transition to zero demand.
    old = new = relief = 0
    for duration, request, before, after in (
        (seconds - 1, top, full, raised),
        (1, top, full, first),
        (SAMPLE_S, levels[1], first, first),
        (SAMPLE_S, levels[2], low, bottom),
        (SAMPLE_S, levels[3], low, bottom),
        (SAMPLE_S, 0, 0, 0),
    ):
        demand = request + GRID_TARGET if request else 0
        for _ in range(duration):
            old = max(old - rate, min(old + rate, before))
            new = max(new - rate, min(new + rate, after))
            relief += max(0, request - old) - max(0, request - new)
            if relief < 0 or new > max(old, demand):
                return None
    if not relief:
        return None
    return Plateau(top, raised, first, now_ms + drop * SAMPLE_MS - 1000)


class FallingRequests:
    """Learn a short descending sequence from past requests only."""

    def __init__(self) -> None:
        self._history: deque[list[int]] = deque(maxlen=2)
        self._steps: list[int] = []
        self._last: int | None = None
        self._pair: tuple[int, int] | None = None
        self.paired_cuts = 0

    def refine(
        self,
        sample: BatterySample,
        proposed: int,
        rate: int,
        peak: int,
        conserve: bool,
        *,
        protect_zero: bool = False,
    ) -> int:
        """Refine two existing reductions. All rises retain the coarse grid."""
        pair, self._pair = self._pair, None
        ordinary = floor_step(proposed)
        if ordinary <= sample.limit <= proposed:
            # Keep an already dispatched fine cap inside its original bin.
            return sample.limit
        if (
            not conserve
            or len(self._history) != 2
            or self._history[0] != self._history[1]
            or sample.output != sample.limit
            or sample.available < sample.request
        ):
            return ordinary
        levels = self._history[-1]
        if self._steps != levels[: len(self._steps)]:
            return ordinary
        if (
            len(self._steps) == 2
            and proposed == sample.request
            and sample.limit == floor_step(levels[0])
        ):
            self._pair = paired_limits(levels, rate, peak)
            if self._pair is not None:
                return self._pair[0]
        # The normal grouping rule must independently authorize the
        # second cut on a fresh sample at the expected first limit.
        if (
            pair is not None
            and len(self._steps) == 3
            and sample.limit == pair[0]
            and proposed == levels[3]
        ):
            self.paired_cuts += 1
            if protect_zero:
                # Do not let a finer last cap raise the first second of
                # export when the next actual request is zero.
                return min(pair[1], max(ordinary, rate))
            return pair[1]
        return ordinary

    def filter(
        self, tick: int, request: int, output: int, rate: int, *, conserve: bool = False
    ) -> int:
        if self._last is None or tick != self._last + SAMPLE_S:
            self._history.clear()
            self._steps = []
            self._pair = None
        self._last = tick
        if self._steps and request >= self._steps[-1]:
            if len(self._steps) > 1:
                self._history.append(self._steps)
            self._steps = []
        # Keep the initial level and at most four reductions. Require two
        # matching cuts in the current sequence before anticipating a third.
        if len(self._steps) < 5:
            self._steps.append(request)
        if len(self._steps) != 3 or len(self._history) != 2:
            return request
        first, last = self._history
        if first != last or last[:3] != self._steps:
            return request
        # The modeled AC trajectory must stay above the present request
        # through the expected next cut(s). Never advance a rise.
        for ahead in range(len(last) - 3, 0, -1):
            if output - ahead * SAMPLE_S * rate >= request:
                return last[2 + ahead]
        # Under pressure trade at most one interval of the next observed
        # step for one fewer command. Never predict a fast drop to zero.
        if (
            conserve
            and len(last) > 3
            and output >= request
            and can_group(last[1], request, last[3], rate)
        ):
            return last[3]
        return request


class CycleRecovery:
    """Share scarce attempts across repeated loads that return to zero."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._last: int | None = None
        self._zero = False
        self._cycle: list[int] = []
        self._history: deque[list[int]] = deque(maxlen=2)
        self._plan: int | None = None
        self._plateau: Plateau | None = None

    def plateau_limit(
        self, sample: BatterySample, conserve: bool, peak: int, budget: WriteBudget
    ) -> int | None:
        """Pass the whole proposed rise through the existing 30-second hold."""
        if len(self._cycle) == 1:
            self._plateau = None
            if (
                conserve
                and sample.limit == sample.output == 0
                and len(self._history) == 2
                and self._history[0] == self._history[1]
                and sample.request == self._history[0][0]
            ):
                self._plateau = plan_plateau(
                    self._history[0], sample.ms, self._rate, peak
                )
                if self._plateau and not budget.can_lead_cut(self._plateau.cut_ms):
                    self._plateau = None
        plan = self._plateau
        if plan is None:
            return None
        if (
            sample.ms >= plan.cut_ms
            or sample.request != plan.request
            or self._plan is not None
            or (
                len(self._cycle) > 1 + RISE_HOLD_S // SAMPLE_S
                and sample.limit != plan.limit
            )
        ):
            self._plateau = None
            return None
        return plan.limit

    def lead_cut(self, ms: int, cap: int, output: int, available: int) -> int | None:
        """Tighten a confirmed plateau once, without fabricating a heartbeat."""
        plan = self._plateau
        if plan is None or ms != plan.cut_ms:
            return None
        self._plateau = None
        if (
            self._last != ms + 1000 - SAMPLE_MS
            or cap != plan.limit
            or output != cap
            or available < plan.request
        ):
            return None
        return plan.cut

    def _plateau_energy(self, limit: int, seconds: int) -> int:
        """Delivered watt-seconds from rest, including the one-second ramp."""
        ramp = min(seconds, (limit - 1) // self._rate)
        return self._rate * ramp * (ramp + 1) // 2 + limit * (seconds - ramp)

    def _choose(self, budget: WriteBudget) -> int | None:
        if (
            len(self._history) != 2
            or self._history[0] != self._history[1]
            or self._cycle != self._history[0][: len(self._cycle)]
        ):
            return None
        cycle = self._history[0]
        # A high plateau, one sample per descending level, then zero.
        drop = next(i for i, value in enumerate(cycle) if value != cycle[0])
        levels = [cycle[0], *cycle[drop : cycle.index(0)], 0]
        steps = [floor_step(w) for w in levels]
        if not 4 <= len(steps) <= 5 or any(
            not 0 < a - b <= self._rate * SAMPLE_S for a, b in zip(steps, steps[1:])
        ):
            return None
        if not budget.cycle_pressure(len(cycle) * SAMPLE_MS, len(steps)):
            return None
        full, first = steps[:2]
        if full - first > MAX_EARLY_CUT_W:
            return None
        seconds = drop * SAMPLE_S - RISE_HOLD_S
        if seconds * self._rate < full or levels[0] > DISCHARGE_LIMIT:
            return None

        # Count the rise, first drop, remaining positive cuts and zero.
        # Budget for one grouped pair if there are two remaining cuts.
        # Both ramps settle by the second drop. Credit the full rise with
        # the whole first interval to avoid overstating partial relief.
        writes = min(len(steps), 4)
        partial_ws = self._plateau_energy(first, seconds) + first * SAMPLE_S
        full_ws = self._plateau_energy(full, seconds) + levels[1] * SAMPLE_S
        return first if partial_ws * writes > full_ws * (writes - 1) else None

    def observe(self, sample: BatterySample, budget: WriteBudget) -> int | None:
        """Return a ceiling only while the live request matches the learned prefix."""
        request = sample.request
        rising = self._zero and request > 0
        if (
            self._last != sample.ms - SAMPLE_MS
            or sample.available < request
            or (not rising and len(self._cycle) * SAMPLE_MS >= RENEWAL_MS)
        ):
            self._history.clear()
            self._cycle = []
            self._plan = None
            self._plateau = None
            rising = False
        self._last = sample.ms
        self._zero = request == 0
        if rising:
            if self._cycle:
                self._history.append(self._cycle)
            self._cycle = []
            self._plan = None
        elif not self._cycle:
            return None
        i = len(self._cycle)
        self._cycle.append(request)
        # Keep the original request throughout the hold. An abandoned
        # forecast must never survive in the limiter's pending minimum.
        if i * SAMPLE_S == RISE_HOLD_S and not sample.limit and not sample.output:
            self._plan = self._choose(budget)
        if self._plan is not None and (
            i >= len(self._history[0]) or request != self._history[0][i] or not request
        ):
            self._plan = None
        return self._plan


class ReservePriority:
    """Let persistent small loads compete for reserve after a short extra hold."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._start = 0
        self._last: int | None = None
        self._pair: tuple[int, int] | None = None
        self.held = 0

    def filter(self, sample: BatterySample, wish: int, using_reserve: bool) -> int:
        cap, now = sample.limit, sample.ms
        if (
            not using_reserve
            or not MIN_RECOVERY_W <= wish - cap < SMALL_RISE_W
            # A longer pulse can reach a higher peak. Only reallocate a
            # step the plant can reverse in one second if demand falls.
            or wish - cap > self._rate
            or not sample.supports(wish)
        ):
            self._pair = None
            return wish
        if self._last != now - SAMPLE_MS or self._pair != (cap, wish):
            self._start = now
        self._pair = (cap, wish)
        self._last = now
        if now - self._start < EXTRA_HOLD_MS:
            self.held += 1
            return cap
        return wish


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


def conditions(scenario: str, t: int) -> tuple[int, int]:
    if scenario == "mixed-pulses":
        phase = t % 180
        on = 20 <= phase < 55 or 75 <= phase < 160
        return 8000, 3050 + 1200 * on
    if scenario == "staircase":
        return 14000, (
            (9000, 6000, 3000, 0)[min(t % 120 // 5, 3)] if t % 120 < 30 else 12000
        )
    if scenario == "cloudy-pump":
        sun, loads, _ = site("heat-pump", t)
        if t % 1800 < 600:
            sun = 3600
    else:
        sun, loads, _ = site(scenario, t)
    return sun, sum(loads)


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
    battery_aware = battery_aware or optimize
    # The candidate quantizes before the limiter so a paired reduction
    # can retain watt precision without changing the hold or admission.
    refine_cuts = optimize and refine_cuts
    protect_zero = refine_cuts and protect_zero
    step = 1 if refine_cuts else STEP_W
    limiter = PowerLimiter(RATING, step_watts=step, hold_seconds=RISE_HOLD_S)
    falling = FallingRequests()
    recovery = CycleRecovery(rate)
    cycle_rises = 0
    priority = ReservePriority(rate)
    held = peak_export = prior_peak = 0
    grouped = paired = early = 0
    upstream = reference(RATING) if reference else None
    cap = RATING
    output = conditions(scenario, 0)[0]
    writes = peak = late = export = discharge = 0
    zero_peak = zero_export = drop_peak = 0
    previous_demand = 0
    last = None
    recent: deque[int] = deque()
    for tick in range(seconds):
        if tick == restart_at:
            # Restart the simulated controller only. The plant and its last
            # effective limit continue while the journal is reloaded.
            if budget is not None:
                if checkpoint is None:
                    raise ValueError("A budget restart needs a checkpoint path")
                budget.advance(tick * 1000)
                budget.save(checkpoint)
                budget = WriteBudget.resume(
                    checkpoint, now_ms=tick * 1000, readback=cap
                )
            limiter = PowerLimiter(
                RATING, step_watts=step, fallback_watts=cap, hold_seconds=RISE_HOLD_S
            )
            paired += falling.paired_cuts
            # Keep the peak for scoring only. Relearn it after a restart.
            prior_peak, peak_export = peak_export, 0
            falling = FallingRequests()
            recovery = CycleRecovery(rate)
            held += priority.held
            priority = ReservePriority(rate)
        available, demand = conditions(scenario, tick)
        now_ms = tick * 1000
        request = max(0, demand - GRID_TARGET) if now_ms % SAMPLE_MS == 0 else None
        target = None
        cycle_cap = None
        if upstream:
            if request is not None:
                upstream.request(request, tick)
            proposal = upstream.decide(tick, output)
            if proposal is not None:
                target = round(upstream.watt(proposal.level))
                upstream.written(proposal.level, tick)
        else:
            proposed = request
            sample = None
            if battery_aware and request is not None:
                actual = min(available, output)
                sample = BatterySample(
                    ms=now_ms,
                    limit=cap,
                    output=actual,
                    available=available,
                    discharge=min(DISCHARGE_LIMIT, max(0, request - actual)),
                    request=request,
                )
                conserve = False
                if optimize and budget is not None:
                    budget.advance(now_ms)
                    cycle_cap = recovery.observe(sample, budget)
                    conserve = budget.should_conserve() or cycle_cap is not None
                proposed = falling.filter(
                    tick, request, min(cap, actual), rate, conserve=conserve
                )
                grouped += int(proposed != request)
                if cycle_cap is not None:
                    proposed = min(proposed, cycle_cap)
                if refine_cuts:
                    proposed = falling.refine(
                        sample,
                        proposed,
                        rate,
                        peak_export,
                        conserve,
                        protect_zero=protect_zero,
                    )
                if protect_zero and budget is not None:
                    plateau = recovery.plateau_limit(
                        sample, conserve, peak_export, budget
                    )
                    if plateau is not None:
                        proposed = plateau
            ceiling = RATING
            if protect_zero and request is None:
                cut = recovery.lead_cut(now_ms, cap, output, available)
                if cut is not None:
                    ceiling = cut
                    early += 1
            wish = limiter.update(tick, proposed, ceiling_watts=ceiling).limit_watts
            if optimize and sample is not None and budget is not None:
                using_reserve = (
                    budget.utilization() >= 1 and not budget.reserve_pressure()
                )
                wish = priority.filter(sample, wish, using_reserve)
            renew = (
                last is not None and (tick - last) * 1000 >= RENEWAL_MS and cap < RATING
            )
            target = dispatch(budget, now_ms, cap, wish, renew, battery_aware, sample)
        if request is not None and (target if target is not None else cap) > request:
            late += 1
        if target is not None:
            if target > cap and target == cycle_cap:
                cycle_rises += 1
            last = tick
            cap = target
            writes += 1
            while recent and recent[0] <= tick - 3600:
                recent.popleft()
            recent.append(tick)
            peak = max(peak, len(recent))
        # One-second response model. Cloud loss can reduce PV instantly.
        output = min(available, max(output - rate, min(output + rate, cap, available)))
        export += max(0, output - demand)
        peak_export = max(peak_export, output - demand)
        if demand == 0:
            zero_peak = max(zero_peak, output)
            zero_export += output
        if demand < previous_demand:
            drop_peak = max(drop_peak, output - demand)
        previous_demand = demand
        discharge += min(DISCHARGE_LIMIT, max(0, demand - GRID_TARGET - output))
    result = dict(
        writes=writes,
        hour_peak=peak,
        peak_export_w=max(prior_peak, peak_export),
        zero_load_peak_w=zero_peak,
        zero_load_export_ws=zero_export,
        load_drop_peak_w=drop_peak,
        export_ws=export,
        discharge_ws=discharge,
        export_wh=round(export / 3600, 3),
        discharge_wh=round(discharge / 3600, 3),
        cap_above_request_count=late,
    )
    if budget:
        budget.advance((seconds - 1) * 1000)
        result.update(budget.status())
    if battery_aware:
        result["grouped_cuts"] = grouped
    if optimize:
        result["reserve_holds"] = held + priority.held
        result["cycle_rises"] = cycle_rises
        result["paired_cuts"] = paired + falling.paired_cuts
        result["early_cuts"] = early
    return result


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
