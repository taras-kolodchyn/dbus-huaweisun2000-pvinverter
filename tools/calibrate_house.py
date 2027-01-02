"""Fit and independently score a grid-connected Quattro model on saved GX data."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable
    from house_profile import Point, Runs
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from energy_totals import Totals  # noqa: E402
from house_comparison import GridReplay, energy, wh  # noqa: E402
from house_profile import Capture  # noqa: E402
from shadow_daily import trial_windows  # noqa: E402

MAX_DELAY = 6
MIN_POLLS = 10


def context(x: Point) -> tuple[int, int, str]:
    assert x.hub_mode is not None
    return (
        x.position,
        x.hub_mode,
        (
            {1: "active", 0: "inactive"}.get(x.dess_active, "unknown")
            if x.dess_active is not None
            else "unknown"
        ),
    )


def segments(points: Iterable[Point]) -> Runs:
    result: Runs = []
    previous = None
    for x in points:
        if (
            not x.grid
            or x.position not in (1, 2)
            or x.hub_mode not in (1, 2)
            or x.gx_time is None
            or x.pair_time is None
            or x.ac_flow is None
            or (previous is not None and x.time <= previous.time)
        ):
            raise ValueError("Expected chronological grid observations")
        if not x.start and (previous is None or abs(x.time - previous.time - 1) > 1e-6):
            raise ValueError("Missing segment boundary")
        if (
            x.start
            or previous is None
            or context(x) != context(previous)
            or x.target != previous.target
        ):
            result.append([])
        result[-1].append(x)
        previous = x
    return result


def split(runs: Runs) -> tuple[Runs, Runs]:
    """Choose the closest whole-segment boundary to 70% of eligible time."""
    if len(runs) < 2:
        return runs, []
    target = sum(map(len, runs)) * 0.7
    elapsed = 0
    distances = []
    for run in runs[:-1]:
        elapsed += len(run)
        distances.append(abs(target - elapsed))
    i = distances.index(min(distances)) + 1
    return runs[:i], runs[i:]


def _ac(x: Point) -> tuple[float, ...]:
    if x.ac_flow is None:
        raise ValueError("Missing AC measurements")
    return x.ac_flow


def response(runs: Runs) -> tuple[int | None, int]:
    # Compare step magnitudes on the same support at every candidate lag.
    # Held GX rows retain their actual duration but cannot create new steps.
    errors: list[list[float]] = [[] for _ in range(MAX_DELAY + 1)]
    for run in runs:
        demand = [sum(x.loads) - x.pv - x.target for x in run]
        transfer = [sum(_ac(x)) for x in run]
        for i in range(1, len(run) - MAX_DELAY):
            step = demand[i] - demand[i - 1]
            if abs(step) < 200 or run[i].gx_time == run[i - 1].gx_time:
                continue
            for delay, bucket in enumerate(errors):
                j = i + delay
                change = transfer[j] - transfer[j - 1]
                bucket.append(abs(change - step) / abs(step))
    n = len(errors[0])
    if n < 5:
        return None, n
    best, second = sorted((median(values), i) for i, values in enumerate(errors))[:2]
    supported = best[0] < 0.5 and second[0] - best[0] > 0.1
    return best[1] if supported else None, n


def efficiency(gx: Iterable[Point]) -> tuple[float | None, int]:
    samples = []
    for x in gx:
        assert x.measured_battery is not None
        into = sum(max(-w, 0) for w in _ac(x))
        out = sum(max(w, 0) for w in _ac(x))
        if abs(into - out) >= 300:
            samples.append((into, out, x.measured_battery - x.mppt))
    n = len(samples)
    if n < MIN_POLLS:
        return None, n

    def loss(eta: float) -> float:
        return median(abs(a * eta - b / eta - dc) for a, b, dc in samples)

    estimate = min((i / 200 for i in range(160, 201)), key=loss)
    # An optimum at the imposed boundary cannot identify an efficiency.
    return (estimate if 0.8 < estimate < 1 else None), n


def fit(runs: Runs) -> Row | None:
    # Use one vote per sensor epoch, independently for GX and the paired meter.
    gx: dict[float | None, Point] = {}
    meter: dict[float | None, Point] = {}
    for run in runs:
        for x in run:
            gx.setdefault(x.gx_time, x)
            meter.setdefault(x.pair_time, x)
    if min(len(gx), len(meter)) < MIN_POLLS:
        return None
    lag, count = response(runs)
    eta, n = efficiency(gx.values())
    margin = median(
        sum(x.loads) - x.pv - sum(_ac(x)) - x.target for x in meter.values()
    )
    residual = [median(x.outside[i] for x in meter.values()) for i in range(3)]
    return dict(
        delay_s=lag,
        transitions=count,
        eta=eta,
        eta_samples=n,
        margin_w=round(margin, 3),
        gx_updates=len(gx),
        meter_updates=len(meter),
        upstream_w=[round(w, 3) for w in residual],
        candidate_load_w=[round(max(w, 0), 3) for w in residual],
        soc_range=[min(x.soc for x in gx.values()), max(x.soc for x in gx.values())],
    )


def score(
    runs: Runs,
    floor: float,
    profile: Row | None,
    *,
    guard: bool = False,
    rolling: bool = False,
) -> Row:
    replay = GridReplay(floor, profile, guard=guard, rolling=rolling)
    for run in runs:
        for index, x in enumerate(run):
            replay.step(x, restart=index == 0)
    result = replay.report()
    if result is None:
        raise ValueError("Empty replay")
    return result


def validate(runs: Runs, floor: float, profile: Row) -> Row:
    observed = Totals()
    export_by_state = Totals()
    export_pairs = set()
    export_seconds = 0
    outside = 0
    lo, hi = profile["soc_range"]
    for run in runs:
        for x in run:
            assert x.measured_grid is not None and x.measured_battery is not None
            observed.add(energy(x.measured_grid, x.measured_battery))
            if x.measured_grid < 0:
                export_seconds += 1
                export_pairs.add(x.pair_time)
                key = str(x.battery_life) if x.battery_life is not None else "unknown"
                export_by_state[key] -= x.measured_grid
            outside += not lo <= x.soc <= hi
    baseline = score(runs, floor, None)
    calibrated = score(runs, floor, profile)
    guarded = score(runs, floor, profile, guard=True) if outside else calibrated
    rolling = score(runs, floor, profile, guard=True, rolling=True)

    def better(result: Row) -> bool:
        return all(result[k] < baseline[k] for k in ("grid_mae_w", "battery_mae_w"))

    warnings = []
    if outside:
        warnings.append("outside-training-soc")
    if guarded["missed_export_s"]:
        warnings.append("missed-export")
    actual = wh(observed)
    for key, value in actual.items():
        if abs(guarded["energy_wh"][key] - value) > abs(
            baseline["energy_wh"][key] - value
        ):
            warnings.append(key + "-energy-regression")
    return dict(
        warnings=warnings,
        observed_wh=actual,
        export_pairs=len(export_pairs),
        export_s=export_seconds,
        export_by_battery_life=wh(export_by_state),
        baseline=baseline,
        calibrated=calibrated,
        outside_training_soc_s=outside,
        improved=better(calibrated),
        guarded=guarded,
        guarded_improved=better(guarded),
        rolling=rolling,
    )


def evaluate(
    points: Iterable[Point], validation: list[Point] | None = None, floor: float = 20
) -> Row:
    if not 20 <= floor <= 100:
        raise ValueError("Invalid SOC floor")
    train = segments(points)
    if validation is None:
        train, test = split(train)
    else:
        test = segments(validation)
        if train and test and train[-1][-1].time + 1 > test[0][0].time:
            raise ValueError("Overlapping captures")
    grouped: dict[tuple[int, int, str], tuple[Runs, Runs]] = defaultdict(
        lambda: ([], [])
    )
    for index, runs in enumerate((train, test)):
        for run in runs:
            grouped[context(run[0])][index].append(run)
    groups = []
    validated = 0
    for (pos, mode, dess), (earlier, later) in sorted(grouped.items()):
        p = fit(earlier)
        result = validate(later, floor, p) if later and p else None
        if result:
            validated += sum(map(len, later))
        groups.append(
            dict(
                position=pos,
                mode=mode,
                dess=dess,
                training_s=sum(map(len, earlier)),
                holdout_s=sum(map(len, later)),
                profile=p,
                validation=result,
            )
        )
    return dict(
        split="later-capture" if validation is not None else "chronological-segments",
        training_s=sum(map(len, train)),
        training_segments=len(train),
        holdout_segments=len(test),
        validated_s=validated,
        soc_floor=floor,
        unmatched_s=sum(map(len, test)) - validated,
        last_training=train[-1][-1].time if train else None,
        first_validation=test[0][0].time if test else None,
        groups=groups,
    )


def read(path: Path, trial: Path | None) -> tuple[list[Point], Capture]:
    with (gzip.open if path.suffix == ".gz" else open)(
        path, "rt", encoding="utf-8"
    ) as f:
        source = Capture(f, trial_windows(trial))
        points = list(source)
        return points, source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--validate", type=Path)
    parser.add_argument("--trial-dir", type=Path)
    parser.add_argument("--validation-trial-dir", type=Path)
    parser.add_argument("--soc-floor", type=int, default=20)
    args = parser.parse_args()
    if args.validation_trial_dir and not args.validate:
        parser.error("Missing --validate capture")
    try:
        points, a = read(args.capture, args.trial_dir)
        later = b = None
        if args.validate:
            later, b = read(args.validate, args.validation_trial_dir)
            if a.last is None or b.first is None or a.last >= b.first:
                raise ValueError("Validation must follow training")
        result = evaluate(points, later, args.soc_floor)
        result.update(input=a.report(), validation_input=b.report() if b else None)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (ValueError, ArithmeticError, OSError, EOFError, zlib.error) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
