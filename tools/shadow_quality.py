"""Streaming quality checks for extended GX traces. All times are capture seconds."""

from __future__ import annotations

import math
from collections import Counter
from typing import TYPE_CHECKING

from dbus_huaweisun2000_pvinverter.victron_shadow import GX_MAX_AGE

if TYPE_CHECKING:
    from typing import TypeGuard
    from simulation_types import Row


def number(value: object) -> TypeGuard[float]:
    return (type(value) is int or type(value) is float) and math.isfinite(value)


class Timing:
    """Measure observed data age and source cadence, not Modbus round-trip time."""

    ages: Counter[float]
    intervals: Counter[float]
    stamp: float | None

    def __init__(self) -> None:
        self.stamp = None
        self.ages = Counter()
        self.intervals = Counter()
        self.future = self.regressions = self.missing = self.updates = 0

    def add(self, now: float, stamp: float | None, gap: bool) -> None:
        if gap:
            self.stamp = None
        if not number(stamp) or stamp <= 0:
            self.missing += 1
            self.stamp = None
            return
        if stamp > now:
            self.future += 1
            self.stamp = None
            return
        self.ages[round(now - stamp, 3)] += 1
        if self.stamp is not None:
            if stamp == self.stamp:
                return
            if stamp < self.stamp:
                self.regressions += 1
            else:
                self.intervals[round(stamp - self.stamp, 3)] += 1
        self.updates += 1
        self.stamp = stamp

    def report(self) -> Row:
        def summary(hist: Counter[float]) -> Row | None:
            if not hist:
                return None
            left = math.ceil(0.95 * sum(hist.values()))
            for value in sorted(hist):
                left -= hist[value]
                if left <= 0:
                    return dict(p95=value, maximum=max(hist))
            return None

        return dict(
            updates=self.updates,
            missing=self.missing,
            future=self.future,
            regressions=self.regressions,
            age_s=summary(self.ages),
            update_interval_s=summary(self.intervals),
        )


class Coverage:
    """Only bridge adjacent eligible observations in the same operating context."""

    last: float | None
    end: float | None
    context: tuple[object, ...] | None
    valid: float
    longest: float

    def __init__(self) -> None:
        self.last = self.end = self.context = None
        self.valid = self.longest = 0

    def update(self, now: float, context: tuple[object, ...] | None, gap: bool) -> None:
        if self.last is None:
            self.end = now
        elif context is not None and self.context == context and not gap:
            self.valid += now - self.last
        else:
            assert self.end is not None
            self.longest = max(self.longest, now - self.end)
        if context is not None:
            self.end = now
        self.context, self.last = context, now


class Quality:
    first: float | None
    last: float | None
    first_mismatch: float | None
    gap_time: float
    max_interval: float
    states: Counter[str]
    reasons: Counter[str]
    differences: Counter[str]
    max_delta: Counter[str]
    stale_reasons: Counter[str]
    limit_mismatch_reasons: Counter[str]

    def __init__(self) -> None:
        self.timing = {key: Timing() for key in ("pv", "meter_pair", "gx")}
        self.states = Counter()
        self.reasons = Counter()
        self.differences = Counter()
        self.max_delta = Counter()
        self.matches = self.comparable = 0
        self.first = self.last = None
        self.gap_time = self.max_interval = 0
        self.live = Coverage()
        self.comparison = Coverage()
        self.first_mismatch = None
        self.stale_reasons = Counter()
        self.limit_mismatch_reasons = Counter()

    def add(self, record: Row, row: Row, gap: bool) -> None:
        now = record["timestamp"]
        shadow = record.get("shadow", {})
        state = record.get("error") or shadow.get("Victron/State", "missing")
        self.states[state] += 1
        if shadow.get("State") == "stale":
            self.stale_reasons[shadow.get("PairIssue") or "unclassified"] += 1
        gx_stamp = shadow.get(
            "Victron/GxTimestamp", shadow.get("Victron/LastUpdateTimestamp")
        )
        if "PvStartTimestamp" in shadow or "pv_start" in self.timing:
            if "pv_start" not in self.timing:
                self.timing["pv_start"] = Timing()
            self.timing["pv_start"].add(now, shadow.get("PvStartTimestamp"), gap)
        self.reasons[f"{state}/{shadow.get('Victron/Reason') or 'unknown'}"] += 1
        for key, stamp in (
            ("pv", record.get("pv", {}).get("Diagnostics/LastUpdateTimestamp")),
            ("meter_pair", shadow.get("LastUpdateTimestamp")),
            ("gx", gx_stamp),
        ):
            self.timing[key].add(now, stamp, gap)
        # Follow the captured mode, including resets on ESS mode changes.
        context = (
            state,
            shadow.get("Victron/Hub4Mode"),
            shadow.get("Victron/Position"),
            shadow.get("Victron/ActiveInput"),
        )
        keys = ("Target", "Limit", "Reduction")
        stamp = gx_stamp
        live = (
            state in ("grid", "island", "generator")
            and number(stamp)
            and 0 <= now - stamp <= GX_MAX_AGE
            and all(number(shadow.get("Victron/" + k)) for k in keys)
        )
        self.live.update(now, context if live else None, gap)
        good = live and state == row["State"] and all(number(row.get(k)) for k in keys)
        self.comparison.update(now, context if good else None, gap)
        if good:
            self._compare(now, shadow, row, keys)
        if self.first is None:
            self.first = now
        else:
            dt = now - self.last
            self.max_interval = max(self.max_interval, dt)
            if gap:
                self.gap_time += dt
        self.last = now

    def _compare(
        self, now: float, shadow: Row, row: Row, keys: tuple[str, ...]
    ) -> None:
        self.comparable += 1
        same = True
        for k in keys:
            delta = abs(shadow["Victron/" + k] - row[k])
            if delta:
                self.differences[k] += 1
                if k == "Limit":
                    captured = shadow.get("Victron/LimiterReason") or "unknown"
                    modeled = row.get("LimiterReason") or "unknown"
                    self.limit_mismatch_reasons[f"{captured}/{modeled}"] += 1
                self.max_delta[k] = max(self.max_delta[k], delta)
                same = False
        self.matches += same
        if not same and self.first_mismatch is None:
            self.first_mismatch = now

    def report(self) -> Row:
        assert self.last is not None and self.first is not None
        elapsed = self.last - self.first
        return dict(
            live_states=dict(self.states),
            stale_reasons=dict(self.stale_reasons),
            live_reasons=dict(self.reasons),
            timing={key: stream.report() for key, stream in self.timing.items()},
            longest_capture_interval_s=round(self.max_interval, 3),
            gap_s=round(self.gap_time, 3),
            live_estimate_s=round(self.live.valid, 3),
            live_estimate_pct=(
                round(100 * self.live.valid / elapsed, 2) if elapsed else None
            ),
            longest_without_estimate_s=round(self.live.longest, 3),
            comparable_s=round(self.comparison.valid, 3),
            comparable_pct=(
                round(100 * self.comparison.valid / elapsed, 2) if elapsed else None
            ),
            longest_uncompared_s=round(self.comparison.longest, 3),
            comparable_rows=self.comparable,
            matching_rows=self.matches,
            first_mismatch_timestamp=self.first_mismatch,
            mismatches=dict(self.differences),
            limit_mismatch_reasons=dict(self.limit_mismatch_reasons),
            max_error_w=dict(self.max_delta),
        )
