"""Offline write accounting. No transport, background queue or real-time clock."""

from collections import deque
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

HOUR = 3_600_000
DAY = 24 * HOUR
RATING = 30000


def valid(n: int, bound: int | None = None) -> bool:
    return type(n) is int and n >= 0 and (bound is None or n <= bound)


class WriteBudget:
    """Charge every simulated attempt, even if the acknowledgement is lost.

    Windows are open on the left. Only increases may be refused for budget
    reasons. The caller must establish ownership, freshness and safety first.
    """

    def __init__(self, hourly: int = 120, daily: int = 720) -> None:
        if not valid(hourly) or not hourly or not valid(daily) or not daily:
            raise ValueError("Expected positive integer budgets")
        self.hourly = hourly
        self.daily = daily
        self._day: deque[int] = deque()
        self._hour: deque[int] = deque()
        self._now = 0
        self._target = RATING
        self._resume_after = 0
        self._counts = dict(
            writes=0,
            cuts=0,
            raises=0,
            renewals=0,
            over_budget=0,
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

    def admit(
        self, now_ms: int, current: int, target: int, *, renew: bool = False
    ) -> bool:
        if (
            not valid(current, RATING)
            or not valid(target, RATING)
            or type(renew) is not bool
            or (renew and target != current)
        ):
            raise ValueError("Invalid simulated limit")
        self.advance(now_ms)
        if target == current and not renew:
            return False
        usage = max(len(self._hour) / self.hourly, len(self._day) / self.daily)
        if target > current:
            delay = 30000 if usage >= 0.75 else 15000 if usage >= 0.5 else 5000
            if (
                usage >= 1
                or now_ms < self._resume_after
                or (self._day and now_ms - self._day[-1] < delay)
            ):
                self._counts["deferred"] += 1
                return False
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
            version=1,
            now=self._now,
            target=self._target,
            times=list(self._day),
            hourly=self.hourly,
            daily=self.daily,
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
        if not isinstance(data, dict) or data.keys() != {
            "version",
            "now",
            "target",
            "times",
            "hourly",
            "daily",
            "counts",
        }:
            raise ValueError("Invalid budget checkpoint")
        budget = cls(data["hourly"], data["daily"])
        entries = data["times"]
        end = data["now"]
        counts = data["counts"]
        if not (
            data["version"] == 1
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
        ):
            raise ValueError("Inconsistent checkpoint, readback or clock")
        budget._target = readback
        budget._counts = counts
        budget._day.extend(entries)
        budget._hour.extend(entries)
        budget.advance(now_ms)
        budget._resume_after = now_ms + 30000
        return budget
