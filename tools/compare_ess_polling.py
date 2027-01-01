"""Paired synthetic ESS request traces. No D-Bus, TCP or live telemetry."""

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import random
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_dongle import POLICIES, TimedDongle  # noqa: E402


def trial(policy, case, seed, gradient):
    """One minute of night, 90 s unrestricted, a cut, load loss and rebound."""
    with closing(TimedDongle(policy, case, seed, gradient, trace=True)) as lab:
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


def compare(count, gradient):
    if type(count) is not int or not 1 <= count <= 10000:
        raise ValueError("Expected 1 to 10000 seeds")
    report = {}
    for policy in POLICIES:
        runs = [trial(policy, "jitter", seed, gradient) for seed in range(count)]
        times = [r["cut_ms"] for r in runs if r["cut_ms"] is not None]
        report[policy] = dict(
            states=Counter(r["state"] for r in runs),
            median_busy_pct=round(median(r["busy_ms"] for r in runs) / 2400, 2),
            median_writes=median(r["writes"] for r in runs),
            cut_count=len(times),
            missed=count - len(times),
            within_3s=sum(t <= 3000 for t in times),
            median_cut_ms=median(times) if times else None,
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=100)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=5)
    args = parser.parse_args()
    try:
        print(json.dumps(compare(args.seeds, args.gradient), allow_nan=False))
    except ValueError as exc:
        parser.error(str(exc))
