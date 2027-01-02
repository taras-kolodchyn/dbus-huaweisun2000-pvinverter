"""Replay the strongest complete Shadow windows on private beta22 controllers."""

import argparse
import json
import zlib

from check_house_controller import check
from shadow_events import arguments, scan
from simulate_grid_return import metrics


def replay(
    report,
    windows,
    *,
    modes=(1, 2),
    policy="anticipate",
    gradient=0.5,
    floor=20,
    trace=False,
):
    before, after = report["before_s"], report["after_s"]
    runs = []
    for index, window in enumerate(windows):
        for mode in modes:
            result = check(
                window.points, mode, policy, gradient, floor, guard_owner=True
            )
            rows = result.pop("rows")
            if len(rows) != len(window.points) or any(
                r["time"] != p.time for r, p in zip(rows, window.points)
            ):
                raise ValueError("Replay timeline mismatch")
            requests = result.pop("requests")
            result.update(
                window=index + 1,
                request_count=len(requests),
                accepted_requests=sum(r["accepted"] for r in requests),
                rejected_requests=[
                    dict(
                        tick=r["tick"],
                        watts=r["watts"],
                        state=rows[r["tick"]]["state"],
                        ownership=rows[r["tick"]]["ownership"],
                    )
                    for r in requests
                    if not r["accepted"]
                ],
            )
            result["events"] = {}
            for name, t in window.ticks.items():
                period = rows[t : t + after]
                if len(period) != after or t < before:
                    raise ValueError("Incomplete event context")
                # A result without an accepted controller request before the
                # event cannot describe an already running ESS loop.
                active = any(r["accepted"] and r["tick"] + 1 < t for r in requests)
                prior = rows[t - 1]
                result["events"][name] = dict(
                    pre_event_over_limit_w=(
                        max(0, prior["pv_w"] - prior["observed"])
                        if prior["observed"] is not None
                        else None
                    ),
                    pre_event_ownership=prior["ownership"],
                    tick=t,
                    request_before_event=active,
                    before=metrics(rows[t - before : t]),
                    after=metrics(period),
                    recorded_discharge_wh=sum(
                        max(0, -p.measured_battery)
                        for p in window.points[t : t + after]
                    )
                    / 3600,
                )
            if trace:
                result.update(rows=rows, requests=requests)
            runs.append(result)
    return dict(**report, replay=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    parser.add_argument("--mode", type=int, choices=(1, 2))
    parser.add_argument(
        "--policy", choices=("anticipate", "responsive"), default="anticipate"
    )
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    parser.add_argument("--soc-floor", type=int, default=20)
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    if not 20 <= args.soc_floor <= 100:
        parser.error("Expected a modeled SOC floor of 20 to 100 percent")
    try:
        report, windows = scan(args)
        result = replay(
            report,
            windows,
            modes=(args.mode,) if args.mode else (1, 2),
            policy=args.policy,
            gradient=args.gradient,
            floor=args.soc_floor,
            trace=args.trace,
        )
        print(json.dumps(result, allow_nan=False, indent=2))
    except (ValueError, OSError, EOFError, zlib.error, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
