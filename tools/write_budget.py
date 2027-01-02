"""Offline write accounting. No transport, background queue or real-time clock."""

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

HOUR = 3_600_000
DAY = 24 * HOUR
RATING = 30000
SAMPLE_MS = 5000
RENEWAL_MS = 600_000
RISE_DELAY_MS = 30_000
MIN_RECOVERY_W = 1000


def valid(n: int, bound: int | None = None) -> bool:
    return type(n) is int and n >= 0 and (bound is None or n <= bound)


@dataclass(frozen=True)
class BatterySample:
    """One synchronous grid replay observation. Available PV is synthetic."""

    ms: int
    limit: int
    output: int
    available: int
    discharge: int
    request: int

    def matches(self, now_ms: int, current: int) -> bool:
        return (
            valid(self.ms)
            and self.ms == now_ms
            and valid(self.limit, RATING)
            and self.limit == current
            and valid(self.output, RATING)
            and valid(self.available, RATING)
            and self.output <= self.available
            and valid(self.discharge, RATING)
            and valid(self.request, RATING)
        )

    def supports(self, target: int) -> bool:
        return self.output == self.limit and target <= min(
            self.request, self.available, self.limit + self.discharge
        )


class WriteBudget:
    """Charge every simulated attempt, even if the acknowledgement is lost.

    Windows are open on the left. Only increases may be refused for budget
    reasons. The caller must establish ownership, freshness and safety first.
    """

    def __init__(
        self, hourly: int = 120, daily: int = 720, *, recovery_percent: int = 0
    ) -> None:
        if not valid(hourly) or not hourly or not valid(daily) or not daily:
            raise ValueError("Expected positive integer budgets")
        if not valid(recovery_percent, 100):
            raise ValueError("Expected an integer reserve from 0 to 100 percent")
        self.hourly = hourly
        self.daily = daily
        self.recovery_percent = recovery_percent
        self._previous: BatterySample | None = None
        self._day: deque[int] = deque()
        self._hour: deque[int] = deque()
        self._busy_hour = False
        self._overrun_until = 0
        self._now = 0
        self._target = RATING
        self._resume_after = 0
        self._counts = dict(
            writes=0,
            cuts=0,
            raises=0,
            renewals=0,
            over_budget=0,
            recoveries=0,
            no_headroom=0,
            deferred=0,
            hour_peak=0,
            day_peak=0,
        )

    def advance(self, now_ms: int) -> None:
        if not valid(now_ms) or now_ms < self._now:
            raise ValueError("Expected monotonic virtual milliseconds")
        self._now = now_ms
        for window, span in ((self._hour, HOUR), (self._day, DAY)):
            while window and window[0] <= now_ms - span:
                window.popleft()

    def status(self) -> dict[str, int]:
        return dict(self._counts, hour=len(self._hour), day=len(self._day))

    def utilization(self) -> float:
        """Larger rolling fill fraction at the last virtual clock advance."""
        return max(len(self._hour) / self.hourly, len(self._day) / self.daily)

    def _allowances(self) -> tuple[int, int]:
        hour = self.hourly * (100 + self.recovery_percent) // 100
        day = self.daily * (100 + self.recovery_percent) // 100
        return hour, day

    def reserve_pressure(self, *, percent: int = 100) -> bool:
        """True when either window reaches this share of its enlarged limit."""
        hour, day = self._allowances()
        return (
            100 * len(self._hour) >= percent * hour
            or 100 * len(self._day) >= percent * day
        )

    def can_lead_cut(self, cut_ms: int) -> bool:
        """Keep a one-second advance within its reporting hour and rolling peak."""
        if not valid(cut_ms) or not self._now < cut_ms < self._now + RENEWAL_MS:
            return False
        if cut_ms // HOUR != (cut_ms + 1000) // HOUR:
            return False
        # Allow for the rise and all four ungrouped cuts. A prediction
        # must not depend on saving a write or reaching the daily reserve.
        if len(self._day) + 5 > self.daily:
            return False
        # A write exactly one hour before the original cut still counts
        # on its proposed earlier tick. Include the pending plateau rise.
        expires = bisect_right(self._hour, cut_ms - HOUR)
        at_drop = bisect_right(self._hour, cut_ms + 1000 - HOUR)
        projected = len(self._hour) - expires + 2
        return at_drop == expires or projected <= self._counts["hour_peak"]

    def cycle_pressure(self, duration_ms: int, attempts: int) -> bool:
        """Would repeating the observed cycle fill the hour with little day left?"""
        if not valid(duration_ms, RENEWAL_MS) or not duration_ms or not valid(attempts):
            return False
        hour, day = self._allowances()
        expiring = bisect_right(self._day, self._now + duration_ms - DAY)
        return (
            self.recovery_percent > 0
            and 4 * (len(self._day) - expiring) >= 3 * day
            and attempts * HOUR >= duration_ms * hour
        )

    def should_conserve(self) -> bool:
        """Track sustained hourly pressure or a shortage before the next rise."""
        hour, day = self._allowances()
        count = len(self._hour)
        recent = count - bisect_right(self._hour, self._now - RENEWAL_MS)
        if not recent:
            self._busy_hour = False
            self._overrun_until = 0
            return False

        # Mandatory renewals can hide earlier bursts during a long pause.
        # Retain pressure for one hour only if the current hour or the
        # hour rolling out of the daily window was actually busy.
        if len(self._day) > day:
            outgoing = bisect_right(self._day, self._now + HOUR - DAY)
            if 4 * max(count, outgoing) > 3 * hour:
                self._overrun_until = self._now + HOUR
        if self._now < self._overrun_until and 4 * len(self._day) >= 3 * day:
            return True

        # Require both a busy hour and evidence that saving slots matters.
        # Keep a margin of one recent interval to prevent rapid switching
        # when grouping itself brings traffic back below the threshold.
        if 4 * (count + recent) <= 3 * hour:
            self._busy_hour = False
        elif 4 * count > 3 * hour:
            # Leave one renewal interval of capacity at the hourly rate
            # before the daily midpoint. Exclude slots due to expire.
            expiring = bisect_right(self._day, self._now + RENEWAL_MS - DAY)
            projected = len(self._day) - expiring + hour * RENEWAL_MS // HOUR
            if (
                count >= hour
                or recent * HOUR > hour * RENEWAL_MS
                or 2 * projected >= day
            ):
                self._busy_hour = True
        if self._busy_hour:
            return True
        if not self.reserve_pressure(percent=75):
            return False

        # A mostly used daily allowance alone is not a reason to underfeed
        # the load. Project the last rise interval, discounting only slots
        # that will expire. The actual rolling windows remain untouched.
        attempts = count - bisect_right(self._hour, self._now - RISE_DELAY_MS)
        end = self._now + RISE_DELAY_MS
        remaining = min(
            hour - count + bisect_right(self._hour, end - HOUR),
            day - len(self._day) + bisect_right(self._day, end - DAY),
        )
        # Without room for both the cut and a rise, saving a single
        # attempt cannot unblock the next recovery.
        return 2 <= remaining < attempts

    def _can_recover(
        self, current: int, target: int, sample: BatterySample | None
    ) -> bool:
        """Reserve is bounded by total attempts, including cuts and renewals."""
        previous = self._previous
        return (
            target - current >= MIN_RECOVERY_W
            and current == self._target
            and sample is not None
            and previous is not None
            and previous.matches(self._now - SAMPLE_MS, current)
            and previous.supports(target)
            and sample.supports(target)
            and not self.reserve_pressure()
        )

    def admit(
        self,
        now_ms: int,
        current: int,
        target: int,
        *,
        renew: bool = False,
        sample: BatterySample | None = None,
    ) -> bool:
        if (
            not valid(current, RATING)
            or not valid(target, RATING)
            or type(renew) is not bool
            or (renew and target != current)
        ):
            raise ValueError("Invalid simulated limit")
        self.advance(now_ms)
        if sample is not None and (
            not isinstance(sample, BatterySample)
            or not sample.matches(now_ms, current)
            or (target > current and target > sample.request)
        ):
            sample = None
            if target > current:
                self._previous = None
                self._counts["deferred"] += 1
                return False
        if target == current and not renew:
            self._previous = sample
            return False
        usage = self.utilization()
        if target > current:
            # Never spend a command on an already sun-limited inverter.
            # A fresh request must still authorize the next attempt.
            no_room = sample is not None and sample.available <= current
            delay = RISE_DELAY_MS if usage >= 0.75 else 15000 if usage >= 0.5 else 5000
            if (
                no_room
                or now_ms < self._resume_after
                or (self._day and now_ms - self._day[-1] < delay)
                or (usage >= 1 and not self._can_recover(current, target, sample))
            ):
                self._previous = sample
                self._counts["no_headroom"] += int(no_room)
                self._counts["deferred"] += 1
                return False
            self._counts["recoveries"] += int(usage >= 1)
        self._previous = None
        self._hour.append(now_ms)
        self._day.append(now_ms)
        self._target = target
        counts = self._counts
        counts["writes"] += 1
        counts["over_budget"] += int(usage >= 1)
        counts["renewals" if renew else "cuts" if target < current else "raises"] += 1
        counts["hour_peak"] = max(counts["hour_peak"], len(self._hour))
        counts["day_peak"] = max(counts["day_peak"], len(self._day))
        return True

    def save(self, path: Path) -> None:
        """Atomically save one virtual device at a simulation checkpoint."""
        data = dict(
            version=2,
            now=self._now,
            target=self._target,
            times=list(self._day),
            hourly=self.hourly,
            daily=self.daily,
            recovery_percent=self.recovery_percent,
            counts=self._counts,
        )
        with NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                json.dump(data, f, allow_nan=False)
                f.flush()
                os.fsync(f.fileno())
                f.close()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)

    @classmethod
    def resume(cls, path: Path, *, now_ms: int, readback: int) -> "WriteBudget":
        """Reject ambiguous state. Never persist or reissue a postponed rise."""
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or type(data.get("version")) is not int:
            raise ValueError("Invalid budget checkpoint")
        if data["version"] == 1:
            counts = data.get("counts")
            if (
                "recovery_percent" in data
                or not isinstance(counts, dict)
                or {"recoveries", "no_headroom"}.intersection(counts)
            ):
                raise ValueError("Inconsistent legacy checkpoint")
            data["recovery_percent"] = 0
            counts.update(recoveries=0, no_headroom=0)
        if data.keys() != {
            "version",
            "now",
            "target",
            "times",
            "hourly",
            "daily",
            "recovery_percent",
            "counts",
        }:
            raise ValueError("Invalid budget checkpoint")
        budget = cls(
            data["hourly"], data["daily"], recovery_percent=data["recovery_percent"]
        )
        entries = data["times"]
        end = data["now"]
        counts = data["counts"]
        if not (
            data["version"] in (1, 2)
            and valid(end)
            and valid(now_ms)
            and now_ms >= end
            and valid(readback, RATING)
            and valid(data["target"], RATING)
            and readback == data["target"]
            and isinstance(entries, list)
            and all(valid(t) and end - DAY < t <= end for t in entries)
            and entries == sorted(entries)
            and isinstance(counts, dict)
            and counts.keys() == budget._counts.keys()
            and all(valid(n) for n in counts.values())
            and counts["writes"]
            == counts["cuts"] + counts["raises"] + counts["renewals"]
            and len(entries) <= counts["day_peak"] <= counts["writes"]
            and counts["hour_peak"] <= counts["day_peak"]
            and counts["over_budget"] <= counts["writes"]
            and counts["recoveries"] <= min(counts["raises"], counts["over_budget"])
            and counts["no_headroom"] <= counts["deferred"]
        ):
            raise ValueError("Inconsistent checkpoint, readback or clock")
        budget._target = readback
        budget._counts = counts
        budget._day.extend(entries)
        budget._hour.extend(entries)
        budget.advance(now_ms)
        budget._resume_after = now_ms + 30000
        return budget
