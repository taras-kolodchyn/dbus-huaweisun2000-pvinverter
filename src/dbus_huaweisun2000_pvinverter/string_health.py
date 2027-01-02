"""Compare only user-declared peers during their shared unshaded window."""

import math
from dataclasses import dataclass
from statistics import median
from typing import Any

MAX_GAP = 12
CONFIRM_SECONDS = 300
MIN_DAILY_SECONDS = 900


def finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


@dataclass(frozen=True)
class Group:
    inputs: list[int]
    wp: list[float]
    window: list[int]


def groups(profile: dict[str, Any]) -> list[Group]:
    if (
        not isinstance(profile, dict)
        or set(profile) - {"groups", "alarms"}
        or type(profile.get("alarms", False)) is not bool
        or not isinstance(profile.get("groups", []), list)
    ):
        raise ValueError("Invalid monitoring configuration")
    result = []
    assigned: set[int] = set()
    for item in profile.get("groups", []):
        if not isinstance(item, dict) or set(item) != {"inputs", "wp", "window"}:
            raise ValueError("Expected inputs, wp and window")
        group = Group(**item)
        ids, ratings, window = group.inputs, group.wp, group.window
        if not (
            all(isinstance(v, list) for v in (ids, ratings, window))
            and len(ids) >= 2
            and len(ids) == len(ratings)
            and all(type(i) is int and 1 <= i <= 24 for i in ids)
            and len(set(ids)) == len(ids)
            and not assigned.intersection(ids)
            and all(finite(w) and 0 < w <= 100000 for w in ratings)
            and len(window) == 2
            and all(type(m) is int for m in window)
            and 0 <= window[0] < window[1] <= 1440
        ):
            raise ValueError("Invalid or repeated PV group")
        assigned.update(ids)
        result.append(group)
    return result


@dataclass
class Evidence:
    stamp: float
    reference: float
    ratio: float
    state: str
    since: float
    deficit: float


def compare(group: Group, powers: dict[int, float | None], minute: int) -> float | None:
    if not group.window[0] <= minute < group.window[1]:
        return None
    specific = []
    for i, wp in zip(group.inputs, group.wp):
        watts = powers.get(i)
        if watts is None or not 0 <= watts <= 1.4 * wp:
            return None
        specific.append(watts / wp)
    # Two strings have no majority. Only the lower one can be suspect.
    ref = max(specific) if len(specific) == 2 else median(specific)
    if (
        ref < 0.2
        or sum(abs(x - ref) <= 0.15 * ref for x in specific) < (len(specific) + 1) // 2
    ):
        return None
    return ref


def observe(
    previous: Evidence | None,
    stamp: float,
    ref: float,
    rated: float,
    power: float,
    totals: list[float],
) -> tuple[Evidence, str]:
    ratio = power / (ref * rated)
    state = (
        "possible-disconnect"
        if ratio <= 0.03
        else "underperforming" if ratio < 0.75 else "normal"
    )
    deficit = max(0.0, ref * rated - power)
    current = Evidence(stamp, ref, ratio, state, stamp, deficit)
    if previous and 0 < stamp - previous.stamp <= MAX_GAP:
        if abs(ref - previous.reference) > 0.15 * previous.reference:
            return current, "unstable"
        dt = stamp - previous.stamp
        totals[0] += dt
        totals[1] += dt * (ratio + previous.ratio) / 2
        if previous.state == state:
            current.since = previous.since
            if state != "normal" and previous.stamp - current.since >= CONFIRM_SECONDS:
                totals[2] += dt * (deficit + previous.deficit) / 7_200_000
    if state != "normal" and stamp - current.since < CONFIRM_SECONDS:
        return current, "pending"
    return current, state


def declining(days: list[list[float]], fraction: float) -> int:
    """Three consecutive daily time-weighted means, including today so far."""
    if len(days) != 3 or any(row[0] < MIN_DAILY_SECONDS for row in days):
        return 0
    a, b, c = (row[1] / row[0] for row in days)
    return int(a > b > c and c <= a * (1 - fraction))
