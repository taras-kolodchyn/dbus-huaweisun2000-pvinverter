"""Paired synthetic ESS request traces. No D-Bus, TCP or live telemetry."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_dongle import GROUP_MS, POLICIES, TimedDongle  # noqa: E402
from simulate_venus_ess import RAMP_MODES  # noqa: E402


def staircase(gradient: float, mode: str, group_ms: int) -> Row:
    """Repeat four ESS cuts, scoring physical AC separately from 40126."""
    requests = {0: 9000, 2000: 8950, 4000: 8900, 6000: 8850}
    with closing(
        TimedDongle(gradient=gradient, ramp_mode=mode, group_ms=group_ms)
    ) as lab:
        result = dict(gradient_pct_s=gradient, ramp_mode=mode, group_ms=group_ms)
        for ms in range(0, 40001, 100):
            now = 2000 + ms
            lab.advance(now, defer_dispatch=ms in requests)
            if ms in requests:
                if not lab.request(requests[ms]):
                    raise RuntimeError("Staircase request rejected")
                lab.advance(now)
            if ms == 8000:
                result.update(readback_8s_w=lab.observed, ac_8s_w=lab.physical_w)
            if lab.physical_w <= 8850:
                result.setdefault("ac_target_ms", ms)
        return dict(**result, commands=lab.commands, confirmed=lab.confirmed)


def trial(
    policy: str, case: str, seed: int, gradient: float, *, block_overhead_ms: int = 0
) -> Row:
    """One minute of night, 90 s unrestricted, a cut, load loss and rebound."""
    with closing(
        TimedDongle(
            policy,
            case,
            seed,
            gradient,
            trace=True,
            block_overhead_ms=block_overhead_ms,
        )
    ) as lab:
        lab.device.registers.inject("sun", 0)
        lab.night(True)
        lab.advance(60000)
        lab.device.registers.inject("sun", 12000)
        lab.night(False)
        # Avoid locking a policy's poll cadence to the phase of the requests.
        phase = random.Random(seed).randrange(5000) if case == "jitter" else 0
        for second in range(150, 240, 5):
            lab.advance(second * 1000 + phase, defer_dispatch=True)
            if second == 165:
                lab.load_drop()
            lab.request(9000 if second < 165 else 0 if second < 185 else 10500)
        lab.advance(240000)
        result = lab.summary()
        assert lab.trace is not None
        polls = [
            e["ms"] for e in lab.trace if e["event"] == "send" and e["kind"] == "pv"
        ]
        # Time to a verified zero register, never an estimate of AC output.
        confirmations = [
            e["ms"] - 165000 - phase
            for e in lab.trace
            if e["event"] == "reply"
            and e["kind"] == "verify"
            and e["value"] == 0
            and 165000 + phase <= e["ms"] < 185000 + phase
        ]
        result.update(
            night_reads=sum(t < 60000 for t in polls),
            fast_reads=sum(165000 + phase <= t < 171000 + phase for t in polls),
            cut_ms=min(confirmations, default=None),
        )
        return result


def _paired(reference: list[tuple[int, bool]], blocks: list[tuple[int, bool]]) -> Row:
    """Keep regressions visible even if the aggregate success count improves."""
    counts = dict(less_busy=0, more_busy=0, equal_busy=0, gained_3s=0, lost_3s=0)
    for (busy, timely), (new_busy, new_timely) in zip(reference, blocks, strict=True):
        counts["less_busy"] += new_busy < busy
        counts["more_busy"] += new_busy > busy
        counts["equal_busy"] += new_busy == busy
        counts["gained_3s"] += new_timely and not timely
        counts["lost_3s"] += timely and not new_timely
    return counts


def compare(count: int, gradient: float, *, block_overhead_ms: int = 0) -> Row:
    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError("Expected 1 to 10000 seeds")
    report = {}
    adaptive = {}
    for policy in POLICIES:
        runs = [
            trial(policy, "jitter", seed, gradient, block_overhead_ms=block_overhead_ms)
            for seed in range(count)
        ]
        times = [r["cut_ms"] for r in runs if r["cut_ms"] is not None]
        if policy in ("adaptive", "adaptive-blocks"):
            adaptive[policy] = [
                (r["busy_ms"], r["cut_ms"] is not None and r["cut_ms"] <= 3000)
                for r in runs
            ]
        report[policy] = dict(
            states=Counter(r["state"] for r in runs),
            block_overhead_ms=runs[0]["block_overhead_ms"],
            median_requests=median(r["requests"] for r in runs),
            median_reconnects=median(r["reconnects"] for r in runs),
            median_busy_pct=round(median(r["busy_ms"] for r in runs) / 2400, 2),
            median_writes=median(r["writes"] for r in runs),
            cut_count=len(times),
            missed=count - len(times),
            within_3s=sum(t <= 3000 for t in times),
            median_cut_ms=median(times) if times else None,
        )
    report["adaptive-blocks"]["paired_vs_adaptive"] = _paired(
        adaptive["adaptive"], adaptive["adaptive-blocks"]
    )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=100)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=5)
    experiment = parser.add_mutually_exclusive_group()
    experiment.add_argument(
        "--block-overhead-ms",
        type=int,
        default=0,
        help="Add 0–5000 ms per combined FC03 read to test slower block replies",
    )
    experiment.add_argument(
        "--staircase",
        action="store_true",
        help="Compare repeated cuts with and without grouping",
    )
    args = parser.parse_args()
    try:
        report: Row | list[Row]
        if args.staircase:
            report = [
                staircase(args.gradient, m, g)
                for m in RAMP_MODES
                for g in (0, GROUP_MS)
            ]
        else:
            report = compare(
                args.seeds, args.gradient, block_overhead_ms=args.block_overhead_ms
            )
        print(json.dumps(report, allow_nan=False))
    except ValueError as exc:
        parser.error(str(exc))
