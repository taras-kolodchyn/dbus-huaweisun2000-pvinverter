"""Read an offline copy of a 30 kW daylight A/B trial and emit a JSON report."""

import argparse
import json
import math
from pathlib import Path

REGISTERS = {"40125": 1000, "40126": 30000, "42014": 0, "42017": 500, "42019": 0}
GRADIENT = {"A": 500, "B": 5000}


def number(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def read_object(path, issues):
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return obj
    except (OSError, ValueError):
        pass
    issues.append(f"Missing or invalid {path.name}")
    return {}


def read_limits(path, issues):
    limits = {"A": [], "B": []}
    try:
        with path.open(encoding="utf-8") as source:
            for line in source:
                if not line.lstrip().startswith("{"):
                    continue
                event = json.loads(line)
                if not isinstance(event, dict) or "limit" not in event:
                    continue
                leg = event.get("leg")
                if leg in ("A", "B"):
                    limits[leg].append((event.get("at"), event["limit"]))
    except (OSError, ValueError):
        issues.append("Missing or invalid controller.log")
    return limits


def restoration(plan, marker, result):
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


def fit_delay(samples, initial, target, rate):
    """Fit apparent delay at fixed nominal slope using sample completion times."""

    def error(delay):
        total = 0
        for _, end, power, _ in samples:
            predicted = max(target, initial - rate * max(0, end - delay))
            total += (power - predicted) ** 2
        return total / len(samples)

    # Grid spacing is numerical resolution, not timing accuracy.
    delay = min((i / 100 for i in range(951)), key=error)
    return delay, round(math.sqrt(error(delay)), 2)


def measure(leg, plan, result, limits):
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


def analyze(directory):
    issues, plans, results, legs = [], {}, {}, {}
    summary = read_object(directory / "summary.json", issues)
    limits = read_limits(directory / "controller.log", issues)
    for leg in ("A", "B"):
        plan = plans[leg] = read_object(directory / f"{leg}.plan", issues)
        result = results[leg] = read_object(directory / f"{leg}.result", issues)
        marker = read_object(directory / f"{leg}.restored", issues)
        stats = legs[leg] = restoration(plan, marker, result)
        if not stats["registers_restored"]:
            issues.append(f"{leg} register restoration unverified")
        try:
            stats.update(measure(leg, plan, result, limits[leg]))
        except (ValueError, KeyError, TypeError, OverflowError):
            issues.append(f"{leg} incomplete or inconsistent measurement")
            continue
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

    if not (
        summary.get("state") == "compared"
        and summary.get("pending") == []
        and summary.get("restored") == ["A", "B"]
    ):
        issues.append("Trial incomplete or recovery pending")
    observation = "inconclusive"
    profiles = {}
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
    if not issues:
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
    return dict(observation=observation, issues=issues, legs=legs, profiles=profiles)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("Expected a local trial directory")
    print(json.dumps(analyze(args.directory), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
