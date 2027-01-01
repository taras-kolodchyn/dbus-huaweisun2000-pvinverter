#!/usr/bin/env python3
"""Offline grid replay for a 30 kW Huawei with a five-second request cadence."""

import argparse
from collections import deque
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
from write_budget import RATING, SAMPLE_MS, BatterySample, WriteBudget  # noqa: E402

REVISION = "f8480a673beb7daa1aa75a939e904311f98c74b7"
REFERENCE_SHA256 = "7cae747fd52f5746a61fa79e06e1d0225478483921e1c4e77126fc3af1b1e655"
SCENARIOS = ("heat-pump", "clouds", "imbalance", "staircase", "cloudy-pump")
DISCHARGE_LIMIT = 16000
GRID_TARGET = 50
SAMPLE_S = SAMPLE_MS // 1000


class FallingRequests:
    """Learn a short descending sequence from past requests only."""

    def __init__(self) -> None:
        self._history: deque[list[int]] = deque(maxlen=2)
        self._steps: list[int] = []
        self._last: int | None = None

    def filter(self, tick: int, request: int, output: int, rate: int) -> int:
        if self._last is None or tick != self._last + SAMPLE_S:
            self._history.clear()
            self._steps = []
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
        return request


def reference_class(path: Path) -> Any:
    """Only accept the standalone, reviewed math module. No clone or download."""
    source = path.read_bytes()
    if sha256(source).hexdigest() != REFERENCE_SHA256:
        raise ValueError(f"Expected the unmodified kcbam limiter at {REVISION}")
    namespace: dict[str, Any] = {}
    exec(compile(source, "kcbam/power_limiter.py", "exec"), namespace)
    return namespace["PowerLimiter"]


def conditions(scenario: str, t: int) -> tuple[int, int]:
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
) -> dict[str, Any]:
    limiter = PowerLimiter(RATING, step_watts=300)
    falling = FallingRequests()
    grouped = 0
    upstream = reference(RATING) if reference else None
    cap = RATING
    output = conditions(scenario, 0)[0]
    writes = peak = late = export = discharge = 0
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
            limiter = PowerLimiter(RATING, step_watts=300, fallback_watts=cap)
            falling = FallingRequests()
        available, demand = conditions(scenario, tick)
        now_ms = tick * 1000
        request = max(0, demand - GRID_TARGET) if now_ms % SAMPLE_MS == 0 else None
        target = None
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
                proposed = falling.filter(tick, request, min(cap, actual), rate)
                grouped += int(proposed != request)
            wish = limiter.update(tick, proposed).limit_watts
            renew = last is not None and tick - last >= 600 and cap < RATING
            target = dispatch(budget, now_ms, cap, wish, renew, battery_aware, sample)
        if request is not None and (target if target is not None else cap) > request:
            late += 1
        if target is not None:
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
        discharge += min(DISCHARGE_LIMIT, max(0, demand - GRID_TARGET - output))
    result = dict(
        writes=writes,
        hour_peak=peak,
        export_wh=round(export / 3600, 3),
        discharge_wh=round(discharge / 3600, 3),
        cap_above_request_count=late,
    )
    if budget:
        budget.advance((seconds - 1) * 1000)
        result.update(budget.status())
    if battery_aware:
        result["grouped_cuts"] = grouped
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
    budget = WriteBudget(hourly, daily, recovery_percent=recovery_percent)
    # Each policy restarts independently. Keep only the battery-aware journal.
    if restart_at is None:
        strict = replay(scenario, seconds, rate, WriteBudget(hourly, daily))
    else:
        with TemporaryDirectory() as directory:
            strict = replay(
                scenario,
                seconds,
                rate,
                WriteBudget(hourly, daily),
                restart_at=restart_at,
                checkpoint=Path(directory) / "strict.json",
            )
    result: dict[str, Any] = dict(
        scenario=scenario,
        seconds=seconds,
        rate_w_s=rate,
        hourly=hourly,
        daily=daily,
        recovery_percent=recovery_percent,
        unbudgeted=replay(scenario, seconds, rate, None, restart_at=restart_at),
        restart_at=restart_at,
        adaptive=strict,
        battery_aware=replay(
            scenario,
            seconds,
            rate,
            budget,
            restart_at=restart_at,
            checkpoint=checkpoint,
            battery_aware=True,
        ),
    )
    for policy in ("adaptive", "battery_aware"):
        result[policy]["extra_discharge_wh"] = round(
            result[policy]["discharge_wh"] - result["unbudgeted"]["discharge_wh"], 3
        )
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
