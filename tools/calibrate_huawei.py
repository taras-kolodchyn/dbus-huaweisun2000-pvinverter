"""Calibrate a 30 kW offline model from one copied A/B or timer trial."""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from analyze_ess_trial import Trial
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_ess_trial import (  # noqa: E402
    EvidenceError,
    REGISTERS,
    number,
    read_trial,
    require,
)
from huawei_ramp import RATING_W, transition  # noqa: E402


def _check_pair(trial: Trial) -> None:
    """Cross-check the A/B controller record before inferring a free slope."""
    events = trial.events
    require(
        all(number(e.get("utc")) for e in events)
        and all(a["utc"] <= b["utc"] for a, b in zip(events, events[1:]))
        and not any("restore_error" in e or "changed" in e for e in events),
        "Invalid A/B controller timeline",
    )
    require(
        all(
            any(
                plan["utc"] <= e["utc"] <= trial.results[leg]["end"]
                for leg, plan in trial.plans.items()
            )
            for e in events
            if "written" in e
        )
        and all(e["final"] == trial.summary for e in events if "final" in e),
        "Unaccounted command or inconsistent final report",
    )
    for leg, plan in trial.plans.items():
        result = trial.results[leg]
        stats = trial.report["legs"][leg]
        _check_baseline(events, leg, plan, result)
        rows = [e for e in events if plan["utc"] <= e["utc"] <= result["end"]]
        dispatch, reset = _command_window(rows, leg, result, trial.markers[leg])
        _check_observations(events, leg, result, stats, dispatch, reset)
        reported = trial.summary.get("result", {}).get(leg, {})
        require(
            isinstance(reported, dict)
            and reported.get("verified", True) is True
            and all(reported[k] == stats[k] for k in reported.keys() & stats.keys()),
            "Controller and fitted leg metadata disagree",
        )


def _check_baseline(events: list[Row], leg: str, plan: Row, result: Row) -> None:
    baselines = [
        e["samples_W"]
        for e in events
        if e.get("leg") == leg and "samples_W" in e and e["utc"] <= plan["utc"]
    ]
    baseline = baselines[-1] if baselines else []
    require(
        isinstance(plan["serial"], str)
        and plan["serial"].strip()
        and len(baseline) == 7
        and all(type(w) is int and 1000 <= w <= 15000 for w in baseline)
        and median(baseline) == result["baseline"]
        and max(baseline) - min(baseline) <= 0.03 * result["baseline"],
        "Missing identity or unstable A/B baseline",
    )


def _command_window(
    rows: list[Row], leg: str, result: Row, marker: Row
) -> tuple[float, float]:
    target, speed = result["target"], result["gradient"]
    writes = [e for e in rows if "written" in e]
    setup = [(42014, 1)]
    rollback = [(40126, RATING_W), (42019, 0), (42014, 0)]
    if leg == "B":
        setup.append((42017, speed))
        rollback.insert(0, (42017, 500))
    setup.append((42019, 10))
    require(
        [(e["written"], e["value"]) for e in writes]
        == setup + [(40126, target)] + rollback
        and all(number(e["ack_s"]) for e in writes)
        and [e["restored"] for e in rows if "restored" in e] == [REGISTERS],
        "Unexpected A/B command or restoration",
    )
    cap, reset = writes[len(setup) : len(setup) + 2]
    dispatch = cap["utc"] - cap["ack_s"]
    (ready,) = [e for e in rows if "prelimit" in e]
    require(
        writes[len(setup) - 1]["utc"] <= ready["utc"] <= dispatch
        and ready["leg"] == leg
        and ready["prelimit"] == result["initial_W"]
        and ready["baseline"] == result["baseline"]
        and ready["target"] == target
        and ready["readback"] == {**REGISTERS, "42014": 1, "42017": speed, "42019": 10}
        and cap["ack_s"] == result["ack_s"],
        "A/B setup or acknowledgement mismatch",
    )
    (restored,) = [e for e in rows if "restored" in e]
    require(
        writes[-1]["utc"] <= marker["utc"] <= restored["utc"]
        and restored["leg"] == leg,
        "A/B rollback checks out of order",
    )
    return dispatch, reset["utc"] - reset["ack_s"]


def _check_observations(
    events: list[Row], leg: str, result: Row, stats: Row, dispatch: float, reset: float
) -> None:
    (post,) = [e for e in events if e.get("leg") == leg and "after_W" in e]
    require(
        post["after_W"] == result["after_W"]
        and post["recovered"] is True
        and 0 <= post["utc"] - result["end"] <= 1,
        "A/B post-rollback observations disagree",
    )
    timed = [
        e for e in events if e.get("leg") == leg and ("sample" in e or "limit" in e)
    ]
    require(
        [e["sample"] for e in timed if "sample" in e] == result["samples"]
        and stats["limit_released_s"] is None,
        "Conflicting A/B power samples or early release",
    )
    previous = result["ack_s"]
    for e in timed:
        start, end = e["sample"][:2] if "sample" in e else (e["at"], e["at"])
        require(
            previous <= start <= end
            and end > previous
            and abs(e["utc"] - dispatch - end) <= 0.1
            and dispatch + end <= reset,
            "Inconsistent A/B observation window",
        )
        previous = end


def _leg(result: Row, stats: Row) -> Row:
    initial, target = result["initial_W"], result["target"]
    baseline = result["baseline"]
    tolerance = round(baseline * 0.01)
    gradient = result["gradient"] / 1000
    ack, first = stats["ack_s"], stats["first_limit_read_s"]
    require(0 < ack <= first <= 60, "Inconsistent command timing")
    samples = result["samples"]
    release = stats.get("first_normal_interval_s")
    up = dict(status="untimed-recovery", fit=None)
    if release:
        # Keep the uncertain release window out of both fits. Power after
        # Cerbo rollback has no per-sample clock and is never used as a ramp.
        earliest, confirmed = release
        rising = [
            (a - earliest, b - earliest, w, s)
            for a, b, w, s in samples
            if a >= confirmed
        ]
        samples = [p for p in samples if p[1] <= earliest]
        if len(samples) >= 2 and all(
            abs(p[2] - target) <= tolerance for p in samples[-2:]
        ):
            up = transition(rising, target, baseline, tolerance)
            up["origin_s"] = earliest
    down = transition(samples, initial, target, tolerance, nominal=gradient)
    if not stats["baseline_returned"]:
        down = up = dict(
            status="baseline-not-recovered", fit=None, nominal_delay_s=None
        )
    return dict(
        configured_pct_s=gradient,
        initial_W=initial,
        baseline_W=baseline,
        target_W=target,
        tolerance_W=tolerance,
        sample_count=len(result["samples"]),
        ack_s=ack,
        acceptance_window_s=[0, ack],
        first_limit_read_s=first,
        registers_restored=stats["registers_restored"],
        baseline_returned=stats["baseline_returned"],
        down=down,
        up=up,
    )


def calibrate(directory: Path) -> Row:
    """Return only numerical evidence and controlled diagnostics, never raw logs."""
    report: Row = dict(rating_W=RATING_W, issues=[], legs={}, timer=None)
    try:
        trial = read_trial(directory)
        if trial.report["issues"]:
            report["issues"] = trial.report["issues"]
            return report
        stats = trial.report["legs"]
        if "T" not in stats:
            _check_pair(trial)
        else:
            report["timer"] = {
                **trial.report["hypotheses"],
                **{
                    k: stats["T"][k]
                    for k in (
                        "timer_s",
                        "timer_alignment",
                        "first_normal_interval_s",
                        "last_reduced_begin_s",
                        "cerbo_release",
                        "poll_bound_s",
                    )
                },
            }
        report["legs"] = {
            leg: _leg(result, stats[leg]) for leg, result in trial.results.items()
        }
    except EvidenceError as exc:
        report["issues"].append(str(exc))
    except (KeyError, TypeError, ValueError, IndexError, OverflowError, AttributeError):
        report["issues"].append("Malformed or incomplete trial evidence")
    return report


def simulation_options(
    directory: Path,
    leg: str,
    nominal_bound: str | None,
    recovery_gradient: float | None,
) -> tuple[Row, str, int]:
    """Always refit the source evidence before replay."""
    report = calibrate(directory)
    if report["issues"] or leg not in report["legs"]:
        raise ValueError(
            "No validated leg. Inspect the archive with calibrate_huawei.py"
        )
    data = report["legs"][leg]
    down, up = data["down"], data["up"]
    if down["fit"]:
        if nominal_bound:
            raise ValueError("Cannot override an identified down ramp")
        gradient = down["fit"]["rate_pct_s"]
        delay = down["fit"]["delay_s"]
        source = "fitted"
    elif nominal_bound and down["nominal_delay_s"]:
        gradient = data["configured_pct_s"]
        delay = down["nominal_delay_s"][int(nominal_bound == "late")]
        source = "nominal " + nominal_bound
    else:
        raise ValueError("Unresolved down ramp. Check nominal bounds before replay")
    if up["fit"]:
        if recovery_gradient is not None:
            raise ValueError("Cannot override an identified recovery rate")
        recovery_gradient = up["fit"]["rate_pct_s"]
        recovery = "fitted"
    elif recovery_gradient is None or not 0 < recovery_gradient <= 100:
        raise ValueError(
            "Unknown recovery rate. Supply --recovery-gradient in (0, 100]"
        )
    else:
        recovery = "assumed"
    if not 0 <= delay <= 60:
        raise ValueError("Response outside the simulator window")
    options = dict(
        gradient=gradient,
        response_delay=delay,
        ack_delay=data["ack_s"],
        readback_delay=math.ceil(data["first_limit_read_s"]),
        recovery_gradient=recovery_gradient,
    )
    note = (
        f"Down {source} {gradient:.4g}%/s, delay {delay:.4f}s. "
        f"Recovery {recovery} {recovery_gradient:.4g}%/s with assumed zero delay."
    )
    timer_s = report["timer"]["timer_s"] if report["timer"] else 10
    return options, note, timer_s


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("Expected a local trial directory")
    print(json.dumps(calibrate(args.directory), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
