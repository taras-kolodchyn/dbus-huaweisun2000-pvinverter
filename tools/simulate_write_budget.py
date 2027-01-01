#!/usr/bin/env python3
"""Offline grid replay for a 30 kW Huawei with a five-second request cadence."""

import argparse
from collections import deque
from hashlib import sha256
import json
from pathlib import Path
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402
from simulate_shadow_stability import site  # noqa: E402
from write_budget import RATING, WriteBudget  # noqa: E402

REVISION = "f8480a673beb7daa1aa75a939e904311f98c74b7"
REFERENCE_SHA256 = "7cae747fd52f5746a61fa79e06e1d0225478483921e1c4e77126fc3af1b1e655"
SCENARIOS = ("heat-pump", "clouds", "imbalance", "staircase")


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
    sun, loads, _ = site(scenario, t)
    return sun, sum(loads)


def replay(
    scenario: str,
    seconds: int,
    rate: int,
    budget: WriteBudget | None,
    reference: Any = None,
    restart_at: int | None = None,
    checkpoint: Path | None = None,
) -> dict[str, Any]:
    limiter = PowerLimiter(RATING, step_watts=300)
    upstream = reference(RATING) if reference else None
    cap = RATING
    output = conditions(scenario, 0)[0]
    writes = peak = late = export = discharge = 0
    last = None
    recent: deque[int] = deque()
    for tick in range(seconds):
        if tick == restart_at and budget is not None and checkpoint is not None:
            # Restart the simulated controller only. The plant and its last
            # effective limit continue while the journal is reloaded.
            budget.save(checkpoint)
            budget = WriteBudget.resume(checkpoint, now_ms=tick * 1000, readback=cap)
            limiter = PowerLimiter(RATING, step_watts=300, fallback_watts=cap)
        available, demand = conditions(scenario, tick)
        request = max(0, demand - 50) if tick % 5 == 0 else None
        target = None
        if upstream:
            if request is not None:
                upstream.request(request, tick)
            proposal = upstream.decide(tick, output)
            if proposal is not None:
                target = round(upstream.watt(proposal.level))
                upstream.written(proposal.level, tick)
        else:
            wish = limiter.update(tick, request).limit_watts
            renew = last is not None and tick - last >= 600 and cap < RATING
            allowed = wish != cap
            if budget is not None:
                allowed = budget.admit(tick * 1000, cap, wish)
            if allowed:
                target = wish
            elif renew:
                if budget is None or budget.admit(tick * 1000, cap, cap, renew=True):
                    target = cap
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
        discharge += min(16000, max(0, demand - 50 - output))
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
    return result


def run(
    scenario: str,
    seconds: int = 28800,
    *,
    hourly: int = 120,
    daily: int = 720,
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
    budget = WriteBudget(hourly, daily)
    result = dict(
        scenario=scenario,
        seconds=seconds,
        rate_w_s=rate,
        hourly=hourly,
        daily=daily,
        unbudgeted=replay(scenario, seconds, rate, None),
        restart_at=restart_at,
        adaptive=replay(
            scenario,
            seconds,
            rate,
            budget,
            restart_at=restart_at,
            checkpoint=checkpoint,
        ),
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
