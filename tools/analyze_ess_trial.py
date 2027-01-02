"""Read a local 30 kW A/B or single timer trial and emit a JSON report."""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from typing import Any, TypeGuard
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_watchdog import TIMER_MODES  # noqa: E402

REGISTERS = {"40125": 1000, "40126": 30000, "42014": 0, "42017": 500, "42019": 0}
GRADIENT = {"A": 500, "B": 5000}


@dataclass(repr=False)
class Trial:
    """Keep private inputs separate from the publishable analysis."""

    report: Row
    events: list[Row]
    plans: Row
    results: Row
    markers: Row
    summary: Row


def number(value: object) -> TypeGuard[float]:
    return (type(value) is int or type(value) is float) and 0 <= value < math.inf


def read_object(path: Path, issues: list[str]) -> Row:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return obj
    except (OSError, ValueError):
        pass
    issues.append(f"Missing or invalid {path.name}")
    return {}


def read_events(path: Path, issues: list[str]) -> list[Row]:
    events = []
    try:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.lstrip().startswith("{"):
                    continue
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError
                events.append(row)
    except (OSError, ValueError):
        issues.append("Missing or invalid controller.log")
    return events


def restoration(plan: Row, marker: Row, result: Row) -> Row:
    initial = plan.get("initial")
    verified = marker.get("verified")
    if not isinstance(initial, dict) or not isinstance(verified, dict):
        return dict(registers_restored=False, mismatched_registers=None)
    mismatch = [
        key
        for key, value in REGISTERS.items()
        if type(initial.get(key)) is not int
        or type(verified.get(key)) is not int
        or initial[key] != value
        or initial[key] != verified[key]
    ]
    current = (
        number(plan.get("utc"))
        and number(marker.get("utc"))
        and 0 <= marker["utc"] - plan["utc"] <= 900
        and (
            "end" not in result
            or (number(result["end"]) and marker["utc"] <= result["end"])
        )
    )
    return dict(
        registers_restored=current and not mismatch, mismatched_registers=mismatch
    )


def fit_delay(
    samples: Sequence[Sequence[float]], initial: float, target: float, rate: float
) -> tuple[float, float]:
    """Fit apparent delay at fixed nominal slope using sample completion times."""

    def error(delay: float) -> float:
        total: float = 0
        for _, end, power, _ in samples:
            predicted = max(target, initial - rate * max(0, end - delay))
            total += (power - predicted) ** 2
        return total / len(samples)

    # Grid spacing is numerical resolution, not timing accuracy.
    delay = min((i / 100 for i in range(951)), key=error)
    return delay, round(math.sqrt(error(delay)), 2)


def measure(leg: str, plan: Row, result: Row, limits: Sequence[Sequence[float]]) -> Row:
    baseline, initial, target = (
        result["baseline"],
        result["initial_W"],
        result["target"],
    )
    if not (
        all(type(v) is int for v in (baseline, initial, target))
        and 1000 <= baseline <= 15000
        and 1000 <= initial <= 15000
        and abs(initial - baseline) <= baseline * 0.02
        and target == (9 * baseline + 9) // 10
        and plan["leg"] == leg
        and plan["baseline"] == baseline
        and plan["target"] == target
        and plan["speed"] == result["gradient"] == GRADIENT[leg]
        and number(plan["utc"])
        and number(result["end"])
        and plan["utc"] <= result["end"]
    ):
        raise ValueError("inconsistent trial metadata")
    ack = result["ack_s"]
    samples = result["samples"]
    if not number(ack) or not isinstance(samples, list) or not samples:
        raise ValueError("missing samples or acknowledgement")
    previous = ack
    for start, end, watts, status in samples:
        if not (
            number(start)
            and number(end)
            and previous <= start <= end <= 60
            and type(watts) is int
            and 0 < watts <= 33000
            and status in (512, 513)
        ):
            raise ValueError("invalid sample or timestamps")
        previous = end

    tolerance = max(5, round(0.01 * baseline))
    interval = None
    stable_at = None
    for i, (left, right) in enumerate(zip(samples, samples[1:])):
        if all(abs(p[2] - target) <= tolerance for p in (left, right)):
            interval = [samples[i - 1][0] if i else 0, left[1]]
            stable_at = right[1]
            break
    first_drop = next(
        (p[1] for p in samples if p[2] <= initial - baseline * 0.03), None
    )
    first_limit, released_at = _limit_times(limits, ack, target)
    post = result["after_W"]
    recovered = (
        result["recovered"] is True
        and isinstance(post, list)
        and len(post) == 3
        and all(type(w) is int and abs(w - baseline) <= 0.03 * baseline for w in post)
    )
    gradient = GRADIENT[leg] / 1000
    delay = residual = None
    if any(target + tolerance < p[2] < initial - tolerance for p in samples):
        delay, residual = fit_delay(samples, initial, target, 30000 * gradient / 100)
    return dict(
        gradient_pct_s=gradient,
        baseline_W=baseline,
        initial_W=initial,
        target_W=target,
        ack_s=ack,
        first_limit_read_s=first_limit,
        first_drop_s=first_drop,
        tolerance_W=tolerance,
        observed_interval_s=interval,
        stable_at_s=stable_at,
        limit_released_s=released_at,
        baseline_returned=recovered,
        fitted_delay_s=delay,
        fit_rmse_W=residual,
    )


def _limit_times(
    limits: Sequence[Sequence[float]], ack: float, target: int
) -> tuple[float | None, float | None]:
    first_limit = None
    released_at = None
    previous = ack
    for at, value in limits:
        if not number(at) or not previous <= at <= 60 or value not in (target, 30000):
            raise ValueError("invalid limit readback")
        if value == target and first_limit is None:
            first_limit = at
        if value == 30000 and first_limit is not None and released_at is None:
            released_at = at
        previous = at
    return first_limit, released_at


def timer_restoration(
    plan: Row, marker: Row, result: Row, events: list[Row], summary: Row
) -> Row:
    stats = restoration(plan, marker, result)
    checks = [r for r in events if "checked_originals" in r][-3:]
    stats["registers_restored"] = (
        stats["registers_restored"]
        and summary.get("pending") == []
        and summary.get("restored") == ["T"]
        and [r.get("delay_s") for r in checks] == [0, 1, 5]
        and all(
            r["checked_originals"] == REGISTERS
            and plan["utc"] <= r["utc"] <= marker["utc"]
            for r in checks
        )
        and any(
            r.get("leg") == "T"
            and r.get("restored") == REGISTERS
            and r["utc"] >= marker["utc"]
            for r in events
        )
    )
    if stats["registers_restored"]:
        stats["verified_registers"] = dict(REGISTERS)
    return stats


class EvidenceError(ValueError):
    """A controlled error without potentially private log contents."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def timer_command(plan: Row, result: Row, intents: Any, events: list[Row]) -> float:
    """Tie the one watt limit to the recorded setup, ownership and dispatch."""
    timer, baseline, target = plan["timer_s"], plan["baseline"], plan["target"]
    initial, ack = result["initial_W"], result["ack_s"]
    require(
        plan["leg"] == "T"
        and isinstance(plan["serial"], str)
        and plan["serial"]
        and plan["initial"] == REGISTERS
        and all(type(v) is int for v in (timer, baseline, target, initial))
        and timer in (10, 30, 60, 90, 120)
        and result["timer_s"] == timer
        and 1000 <= baseline <= 15000
        and 1000 <= initial <= 15000
        and abs(initial - baseline) <= 0.02 * baseline
        and target == (9 * baseline + 9) // 10
        and result["baseline"] == baseline
        and result["target"] == target
        and plan["speed"] == result["gradient"] == 500
        and number(plan["utc"])
        and number(result["end"])
        and number(ack),
        "Inconsistent timer metadata",
    )
    setup = [(42014, 1), (42019, timer), (40126, target)]
    writes = [e for e in events if "written" in e]
    require(
        [(e["written"], e["value"]) for e in writes[:3]] == setup
        and writes[2]["ack_s"] == ack,
        "Unconfirmed setup or limit",
    )
    previous = plan["utc"]
    for (address, value), event in zip(setup, writes):
        intent = intents[address]
        require(
            intent["addr"] == address
            and intent["value"] == value
            and number(intent["utc"])
            and number(event["ack_s"])
            and previous <= intent["utc"] <= event["utc"] - event["ack_s"] + 0.001,
            "Missing or inconsistent write intent",
        )
        previous = event["utc"]
    (ready,) = [e for e in events if "prelimit" in e]
    require(
        ready.get("leg") == "T"
        and ready["prelimit"] == initial
        and ready["baseline"] == baseline
        and ready["target"] == target
        and ready["readback"] == {**REGISTERS, "42014": 1, "42019": timer}
        and writes[1]["utc"] <= ready["utc"] <= intents[40126]["utc"],
        "Unverified timer before limit",
    )
    delay: float = writes[2]["utc"] - ack
    return delay


def timer_series(
    result: Row, events: list[Row], dispatch: float, stats: Row
) -> Sequence[Sequence[float]]:
    """Check both copies of each stream and bound gaps around the crossing."""
    timer, ack, target = result["timer_s"], result["ack_s"], result["target"]
    expected = {"42014": 1, "42019": timer, "42017": 500, "40125": 1000, "42000": 0}
    samples, limits, configs = [], [], []
    previous = ack
    for event in events:
        if "sample" in event:
            start, end, watts, status = event["sample"]
            require(
                type(watts) is int and 0 < watts <= 33000 and status in (512, 513),
                "Invalid power or inverter state",
            )
            samples.append(event["sample"])
        elif "limit" in event:
            start, end, value = event["begin"], event["at"], event["limit"]
            require(type(value) is int and value in (target, 30000), "Unexpected limit")
            limits.append([start, end, value])
        elif "config" in event:
            start = end = event["at"]
            require(event["config"] == expected, "Configuration changed")
            configs.append([end, event["config"]])
        else:
            continue
        require(
            number(start)
            and number(end)
            and previous <= start <= end
            and end > previous
            and abs(event["utc"] - dispatch - end) < 1,
            "Invalid observation timestamps",
        )
        previous = end
    require(
        samples
        and limits
        and configs
        and samples == result["samples"]
        and limits == result["limits"]
        and configs == result["configs"]
        and not any("changed" in e for e in events),
        "Inconsistent observation streams or changed settings",
    )
    duration = samples[-1][1]

    def max_gap(times: Iterable[float]) -> float:
        stamps = [0, *times, duration]
        return round(max(b - a for a, b in zip(stamps, stamps[1:])), 4)

    def median(lo: int, hi: int) -> float | None:
        vals = sorted(w for start, end, w, _ in samples if start >= lo and end <= hi)
        return vals[len(vals) // 2] if vals else None

    post = result["after_W"]
    baseline = result["baseline"]
    require(
        isinstance(post, list)
        and len(post) == 3
        and all(type(w) is int and abs(w) <= 33000 for w in post)
        and result["recovered"]
        is all(abs(w - baseline) <= 0.03 * baseline for w in post),
        "Invalid post-rollback power observations",
    )
    # Use start-to-next-completion bounds. Completion gaps alone could hide
    # an entire timer interval inside a slow successful read.
    polls = sorted([r[:2] for r in samples + limits])
    worst = max(
        end - start for start, (_, end) in zip([0] + [r[0] for r in polls], polls)
    )
    stats.update(
        poll_bound_s=worst,
        timer_s=timer,
        baseline_W=result["baseline"],
        target_W=target,
        ack_s=ack,
        observed_s=duration,
        sample_count=len(samples),
        limit_count=len(limits),
        max_poll_gap_s=max_gap(s[1] for s in samples),
        max_limit_gap_s=max_gap(s[1] for s in limits),
        max_config_gap_s=max_gap(c[0] for c in configs),
        before_median_W=median(timer - 15, timer),
        after_median_W=median(timer + 10, timer + 30),
        post_rollback_W=post,
        baseline_returned=result["recovered"],
    )
    require(
        duration >= timer + 30
        and limits[-1][1] >= duration
        and stats["max_poll_gap_s"] <= 6
        and stats["max_limit_gap_s"] <= 8
        and stats["max_config_gap_s"] <= 25,
        "Incomplete observation or polling gap",
    )
    return limits


def timer_outcome(
    limits: Sequence[Sequence[float]],
    events: list[Row],
    result: Row,
    marker: Row,
    stats: Row,
) -> tuple[str, str]:
    """Classify readback before any restoration. Output watts are contextual."""
    target, timer = result["target"], result["timer_s"]
    hits = [i for i, r in enumerate(limits) if r[2] == target]
    require(hits, "No confirmed reduction")
    stats["first_limit_read_s"] = limits[hits[0]][1]
    require(
        all(r[1] < 5 for r in limits[: hits[0]])
        and hits[-1] - hits[0] + 1 == len(hits),
        "Late confirmation or reduced limit reappeared after release",
    )
    normal = limits[hits[-1] + 1 :]
    require(len(normal) != 1, "Only one normal read before rollback")
    rollback = [e for e in events if "rollback_snapshot" in e]
    last_limit = [e for e in events if "limit" in e][-1]
    current = {**REGISTERS, "42014": 1, "42019": timer, "40126": limits[-1][2]}
    require(
        len(rollback) == 1
        and last_limit["utc"] < rollback[0]["utc"] <= marker["utc"]
        and rollback[0]["rollback_snapshot"] == current,
        "Missing or inconsistent initial rollback snapshot",
    )
    actions = [e for e in events if "rollback_intent" in e]
    resets = [e for e in events if "written" in e][3:]
    order = ([40126] if not normal else []) + [42019, 42014]
    require(len(actions) == len(resets) == len(order), "Unexpected Cerbo writes")
    previous = rollback[0]["utc"]
    for address, intent, reset in zip(order, actions, resets):
        key = str(address)
        require(
            previous <= intent["utc"] <= reset["utc"] <= marker["utc"]
            and intent["rollback_intent"] == reset["written"] == address
            and intent["before"] == current
            and intent["old"] == current[key]
            and reset["value"] == REGISTERS[key],
            "Conflicting or unverified Cerbo writes",
        )
        current[key] = REGISTERS[key]
        previous = reset["utc"]
    checks = [e for e in events if "checked_originals" in e]
    require(
        len(checks) == 3 and previous <= checks[0]["utc"],
        "Missing final register checks after rollback",
    )
    stats["last_reduced_begin_s"] = limits[hits[-1]][0]
    stats["cerbo_release"] = not normal
    if not normal:
        stats["first_normal_interval_s"] = None
        return "retained through observation", "retained"
    # A read can reflect any instant between its start and completion.
    start, end = limits[hits[-1]][0], normal[0][1]
    stats["first_normal_interval_s"] = [start, end]
    alignment = "consistent"
    if end < timer:
        alignment = "early"
    elif start > timer + result["ack_s"]:
        alignment = "late"
    return "returned before rollback", alignment


def _read_timer(directory: Path, events: list[Row], issues: list[str]) -> Trial:
    if not all(number(e.get("utc")) for e in events) or any(
        a["utc"] > b["utc"] for a, b in zip(events, events[1:])
    ):
        issues.append("Invalid controller timestamps")
        events = []
    if not any(directory.glob("T.*")) and not any("written" in row for row in events):
        issues.append("No recorded T trial yet or no qualifying generation")
        report = dict(
            observation="inconclusive",
            issues=issues,
            legs={"T": dict(timer_alignment="inconclusive", registers_restored=None)},
            profiles={},
        )
        return Trial(report, events, {}, {}, {}, {})
    summary = read_object(directory / "summary.json", issues)
    plan = read_object(directory / "T.plan", issues)
    marker = read_object(directory / "T.restored", issues)
    result = read_object(directory / "T.result", issues)
    intents = {
        a: read_object(directory / f"T.{a}", issues) for a in (42014, 42019, 40126)
    }
    stats = timer_restoration(plan, marker, result, events, summary)
    stats["timer_alignment"] = "inconclusive"
    if not stats["registers_restored"]:
        issues.append("T register restoration unverified")
    if summary.get("state") != "completed":
        issues.append("Timer trial incomplete or pending")
    observation = "inconclusive"
    try:
        dispatch = timer_command(plan, result, intents, events)
        limits = timer_series(result, events, dispatch, stats)
        outcome, alignment = timer_outcome(limits, events, result, marker, stats)
        reported = summary["result"]
        expected = {
            k: stats[k]
            for k in (
                "timer_s",
                "ack_s",
                "target_W",
                "baseline_W",
                "observed_s",
                "limit_count",
                "sample_count",
                "first_normal_interval_s",
                "post_rollback_W",
                "baseline_returned",
            )
        }
        expected["config_changed"] = False
        require(
            reported["cap_outcome"] == outcome
            and all(reported.get(k, v) == v for k, v in expected.items()),
            "Controller and local timer observations disagree",
        )
        if not issues:
            observation = outcome
            stats["timer_alignment"] = alignment
    except EvidenceError as exc:
        issues.append(str(exc))
    except (KeyError, TypeError, ValueError, OverflowError):
        issues.append("Incomplete or inconsistent timer measurement")
    report = dict(
        observation=observation, issues=issues, legs={"T": stats}, profiles={}
    )
    return Trial(report, events, {"T": plan}, {"T": result}, {"T": marker}, summary)


def timer_hypotheses(report: Row) -> Row:
    """Filter idealized clocks assuming uninterrupted FC03 and no other writer."""
    stats = report["legs"]["T"]
    alignment = stats["timer_alignment"]
    modes = list(TIMER_MODES)
    compatible = modes
    status = "inconclusive"
    reason = "incomplete-evidence"
    if not report["issues"] and stats.get("registers_restored") is True:
        ttl = stats["timer_s"]
        if stats["poll_bound_s"] >= ttl:
            reason = "polling-not-bounded"
        elif alignment == "consistent" and not stats["cerbo_release"]:
            compatible = ["write"]
            status = "compatible"
            reason = "return-overlaps-dispatch-expiry"
        elif (
            alignment == "retained"
            and stats["last_reduced_begin_s"] > ttl + stats["ack_s"]
        ):
            compatible = ["read", "disconnect", "retain"]
            status = "ambiguous"
            reason = "held-past-latest-dispatch-expiry"
        elif alignment in ("early", "late"):
            compatible = []
            status = "unexplained"
            reason = "return-outside-modeled-window"
        else:
            reason = "expiry-not-bracketed"
    return dict(
        status=status,
        reason=reason,
        compatible=compatible,
        excluded=[m for m in modes if m not in compatible],
        replay=compatible or modes,
        hardware_verified=False,
    )


def read_trial(directory: Path) -> Trial:
    """Validate and retain the same samples for offline model fitting."""
    issues: list[str] = []
    plans, results, legs = {}, {}, {}
    events = read_events(directory / "controller.log", issues)
    if (
        any(directory.glob("T.*"))
        or any(r.get("wait") == "T" or r.get("leg") == "T" for r in events)
        or "timer" in read_object(directory / "armed", [])
    ):
        if any((directory / f"{leg}.plan").exists() for leg in ("A", "B")):
            issues.append("Mixed timer and A/B trials")
        trial = _read_timer(directory, events, issues)
        trial.report["hypotheses"] = timer_hypotheses(trial.report)
        return trial
    summary = read_object(directory / "summary.json", issues)
    markers = {}
    limits: dict[str, list[tuple[Any, int]]] = {"A": [], "B": []}
    for event in events:
        leg = event.get("leg")
        if leg in ("A", "B") and "limit" in event:
            limits[leg].append((event.get("at"), event["limit"]))
    for leg in ("A", "B"):
        plan = plans[leg] = read_object(directory / f"{leg}.plan", issues)
        result = results[leg] = read_object(directory / f"{leg}.result", issues)
        marker = markers[leg] = read_object(directory / f"{leg}.restored", issues)
        legs[leg] = _leg_stats(leg, plan, marker, result, limits[leg], issues)

    if not (
        summary.get("state") == "compared"
        and summary.get("pending") == []
        and summary.get("restored") == ["A", "B"]
    ):
        issues.append("Trial incomplete or recovery pending")
    observation = _compare_legs(summary, plans, results, legs, issues)
    profiles = _profiles(legs) if not issues else {}
    report = dict(observation=observation, issues=issues, legs=legs, profiles=profiles)
    return Trial(report, events, plans, results, markers, summary)


def _profiles(legs: dict[str, Row]) -> Row:
    profiles: Row = {}
    for leg, stats in legs.items():
        if stats["fit_rmse_W"] is None:
            stats["profile_status"] = "unresolved ramp"
        elif stats["fit_rmse_W"] <= stats["tolerance_W"]:
            stats["profile_status"] = "available"
            profiles[leg] = dict(
                gradient=stats["gradient_pct_s"],
                ack_delay=stats["ack_s"],
                response_delay=stats["fitted_delay_s"],
                readback_delay=max(1, math.ceil(stats["first_limit_read_s"])),
            )
        else:
            stats["profile_status"] = "poor fit"
    return profiles


def _compare_legs(
    summary: Row,
    plans: dict[str, Row],
    results: dict[str, Row],
    legs: dict[str, Row],
    issues: list[str],
) -> str:
    observation = "inconclusive"
    a, b = legs.values()
    if not issues and not (
        plans["A"].get("serial")
        and plans["A"]["serial"] == plans["B"].get("serial")
        and 0 <= plans["B"]["utc"] - results["A"]["end"] <= 900
        and abs(a["baseline_W"] - b["baseline_W"]) <= 0.03 * a["baseline_W"]
    ):
        issues.append("Different devices, baselines or pairing window")
    if not issues:
        aa, bb = a["observed_interval_s"], b["observed_interval_s"]
        if aa[1] < bb[0]:
            observation = "A observed earlier"
        elif bb[1] < aa[0]:
            observation = "B observed earlier"
        reported = summary.get("result", {})
        if (
            not isinstance(reported, dict)
            or reported.get("observation", observation) != observation
        ):
            issues.append("Controller and local comparisons disagree")
            observation = "inconclusive"
    return observation


def _leg_stats(
    leg: str,
    plan: Row,
    marker: Row,
    result: Row,
    limits: Sequence[Sequence[float]],
    issues: list[str],
) -> Row:
    stats = restoration(plan, marker, result)
    if not stats["registers_restored"]:
        issues.append(f"{leg} register restoration unverified")
    try:
        stats.update(measure(leg, plan, result, limits))
    except (ValueError, KeyError, TypeError, OverflowError):
        issues.append(f"{leg} incomplete or inconsistent measurement")
        return stats
    if not stats["baseline_returned"]:
        issues.append(f"{leg} baseline did not recover")
    if stats["first_limit_read_s"] is None:
        issues.append(f"{leg} limit readback unavailable")
    if not stats["observed_interval_s"] or stats["first_drop_s"] is None:
        issues.append(f"{leg} insufficient power response")
    elif (
        stats["limit_released_s"] is not None
        and stats["limit_released_s"] < stats["stable_at_s"]
    ):
        issues.append(f"{leg} limit released before the second in-band sample")
    return stats


def analyze(directory: Path) -> Row:
    return read_trial(directory).report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("Expected a local trial directory")
    print(json.dumps(analyze(args.directory), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
