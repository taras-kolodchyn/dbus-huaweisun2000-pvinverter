"""One synthetic FC16 limit, four timer hypotheses, no control renewals."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_ess_trial import analyze  # noqa: E402
from simulate_smart_dongle import (  # noqa: E402
    TIMER_MODES,
    DEVICE_TIMERS,
    RATING,
    private_dongle,
)

CUT = 7
CASES = (
    "poll",
    "silent-open",
    "cerbo-loss",
    "ethernet-loss",
    "dongle-restart",
    "brief-loss",
)


def measure(mode: str, case: str, ttl: int = 90, target: int = 9000) -> Row:
    _validate_case(target, case, ttl)
    end = CUT + ttl + 5
    down = {
        "cerbo-loss": end + 1,
        "ethernet-loss": ttl + 2,
        "dongle-restart": ttl + 3,
        "brief-loss": 2,
    }.get(case)
    expired = observed = last_read = None
    first_reconnected = None
    failures = 0
    with private_dongle(timer_mode=mode, device_ttl=ttl) as d:
        d.write(40126, target)
        d.advance()
        for t in range(1, end + 1):
            if t == CUT and down:
                event = "dongle-restart" if case == "dongle-restart" else "outage"
                d.inject(event, down)
            actual = d.snapshot()["limit_w"]
            if actual == RATING and expired is None:
                expired = t
            if t < CUT or case not in ("silent-open", "cerbo-loss"):
                try:
                    limit = d.read(40126)
                except ConnectionError:
                    failures += 1
                else:
                    if t >= CUT and down and first_reconnected is None:
                        first_reconnected = t
                    if limit == RATING and observed is None:
                        observed = t
                    last_read = t
            d.advance()
        writes = d.snapshot()["accepted"]
    return dict(
        mode=mode,
        case=case,
        ttl_s=ttl,
        cut_s=CUT if case != "poll" else None,
        end_s=end,
        writes=writes,
        expires_s=expired,
        observed_s=observed,
        last_read_s=last_read,
        reconnect_s=first_reconnected,
        failed_reads=failures,
    )


def _validate_case(target: int, case: str, ttl: int) -> None:
    if type(target) is not int or not 0 <= target < RATING:
        raise ValueError("Invalid synthetic watt limit")
    if case not in CASES or type(ttl) is not int or ttl not in DEVICE_TIMERS:
        raise ValueError("Unsupported scenario or timer")


def compare(timers: Sequence[int] = DEVICE_TIMERS) -> list[Row]:
    return [
        measure(mode, case, ttl)
        for ttl in timers
        for mode in TIMER_MODES
        for case in CASES
    ]


def replay_trial(directory: Path) -> Row:
    report = analyze(directory)
    if "hypotheses" not in report:
        raise ValueError("Expected a local T trial copy")
    h = report["hypotheses"]
    stats = report["legs"]["T"]
    rows = []
    if not report["issues"]:
        rows = [
            measure(mode, case, stats["timer_s"], stats["target_W"])
            for mode in h["replay"]
            for case in CASES
        ]
    return dict(
        hypotheses=h,
        issues=report["issues"],
        observation=report["observation"],
        timer_s=stats.get("timer_s"),
        target_w=stats.get("target_W"),
        registers_restored=stats["registers_restored"],
        cases=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS)
    selection.add_argument(
        "--trial", type=Path, help="Local copy of a continuous polling trial"
    )
    args = parser.parse_args()
    output: Row | list[Row]
    if args.trial:
        try:
            output = replay_trial(args.trial)
        except (ValueError, OSError) as exc:
            parser.error(str(exc))
    else:
        output = compare((args.device_ttl,) if args.device_ttl else DEVICE_TIMERS)
    print(json.dumps(output, indent=2, allow_nan=False))
