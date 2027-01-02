"""Fit an apparent linear power transition to interval-timed register reads."""

from __future__ import annotations

import math
from statistics import mean
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from simulation_types import Row

RATING_W = 30000


def _delays(
    lower: Sequence[Sequence[float]],
    upper: Sequence[Sequence[float]],
    seconds_per_watt: float,
) -> list[float] | None:
    earliest = max(t - w * seconds_per_watt for t, w in lower)
    latest = min(t - w * seconds_per_watt for t, w in upper)
    if earliest > latest + 1e-9:
        return None
    return [earliest, max(earliest, latest)]


def _range(
    lower: Sequence[Sequence[float]], upper: Sequence[Sequence[float]]
) -> tuple[float, float] | None:
    """Eliminate delay from each pair of lower and upper bounds."""
    lo: float = 0
    hi = math.inf
    for start, a in lower:
        for end, b in upper:
            # start - a*q <= end - b*q, where q is seconds per watt.
            if a > b:
                lo = max(lo, (start - end) / (a - b))
            elif a < b:
                hi = min(hi, (start - end) / (a - b))
            elif start > end:
                return None
    if hi <= 0 or lo > hi + 1e-12:
        return None
    return lo, max(hi, lo)


def _estimate(
    interior: Sequence[Sequence[float]],
    lower: Sequence[Sequence[float]],
    upper: Sequence[Sequence[float]],
    lo: float,
    hi: float,
) -> Row:
    """Project a midpoint regression onto the feasible delay/rate region."""
    avg_w = mean(w for w, _ in interior)
    avg_t = mean(t for _, t in interior)
    slope = sum((w - avg_w) * (t - avg_t) for w, t in interior) / sum(
        (w - avg_w) ** 2 for w, _ in interior
    )
    q = min(hi, max(lo, slope))
    bounds = _delays(lower, upper, q)
    assert bounds is not None
    first, last = bounds
    delay = min(last, max(first, avg_t - avg_w * q))
    return dict(
        rate_W_s=1 / q,
        rate_pct_s=100 / (q * RATING_W),
        delay_s=delay,
    )


def transition(
    samples: Sequence[Sequence[float]],
    initial: float,
    target: float,
    tolerance: float,
    *,
    nominal: float | None = None,
) -> Row:
    """Time is relative to dispatch, or earliest possible release for a rise.

    The reading can occur anywhere in its request window. Assume a flat
    baseline, a linear ramp starting at delay d, then a flat target. At
    progress w the crossing time is d + q*w. On either plateau only one
    side of that constraint applies.
    """
    sign = 1 if target > initial else -1
    step = abs(target - initial)
    result: Row = dict(status="incomplete", fit=None, nominal_delay_s=None)
    if step <= 2 * tolerance or len(samples) < 2:
        return result
    lower: list[tuple[float, float]] = [(0, 0)]
    upper: list[tuple[float, float]] = []
    interior = []
    previous_start: float = 0
    reached = 0
    for start, end, power, _ in samples:
        w = sign * (power - initial)
        if not -tolerance <= w <= step + tolerance:
            return {**result, "status": "outside-step"}
        if w + tolerance < step:
            if reached:
                return {**result, "status": "unstable-target"}
            lower.append((start, w + tolerance))
        else:
            result.setdefault("arrival_window_s", [previous_start, end])
            reached += 1
        if w > tolerance:
            upper.append((end, w - tolerance))
            result.setdefault("motion_window_s", [previous_start, end])
            if w + tolerance < step:
                interior.append((w, (start + end) / 2))
        previous_start = start
    result["interior_samples"] = len(interior)
    if reached < 2:
        return result
    return _fit_transition(result, lower, upper, interior, tolerance, nominal)


def _fit_transition(
    result: Row,
    lower: Sequence[Sequence[float]],
    upper: Sequence[Sequence[float]],
    interior: Sequence[Sequence[float]],
    tolerance: float,
    nominal: float | None,
) -> Row:
    bounds = _range(lower, upper)
    if bounds is None:
        return {**result, "status": "inconsistent-ramp"}
    lo, hi = bounds
    result["rate_bounds_W_s"] = [1 / hi, 1 / lo if lo else None]
    earliest = _delays(lower, upper, hi)
    latest = _delays(lower, upper, lo)
    assert earliest is not None and latest is not None
    result["delay_bounds_s"] = [
        earliest[0],
        latest[1],
    ]
    if nominal is not None:
        result["nominal_delay_s"] = _delays(lower, upper, 100 / (nominal * RATING_W))

    # Repeated reads of one cached value cannot establish a ramp.
    if len({w for w, _ in interior}) < 3:
        return {**result, "status": "sparse"}
    levels = [w for w, _ in interior]
    if (
        max(levels) - min(levels) <= 2 * tolerance
        or lo == 0
        or hi > 2 * lo
        or 1 / lo > RATING_W
    ):
        return {**result, "status": "wide-interval"}
    return {
        **result,
        "status": "fitted",
        "fit": _estimate(interior, lower, upper, lo, hi),
    }
