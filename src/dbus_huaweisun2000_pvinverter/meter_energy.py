"""Calendar totals from paired Huawei import/export counters, in 0.01 kWh."""

from __future__ import annotations

import json
import logging
import math
import os
from datetime import date, datetime, timedelta, tzinfo
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NamedTuple, Protocol, TypeGuard

from .telemetry import Row

LOG = logging.getLogger(__name__)
STATE_FILE = Path("/data/dbus-huaweisun2000-meter.json")
# Indices are part of both the on-disk format and the switch dropdown API.
PERIODS = ("Today", "Yesterday", "This week", "This month", "This year", "All time")
MIDNIGHT_GRACE = 120  # seconds, including the slowest configured poll interval
MAX_DAYS = 370


class Reading(NamedTuple):
    imported: float | None = None
    exported: float | None = None
    partial: bool = False

    @property
    def balance(self) -> float | None:
        if self.imported is None or self.exported is None:
            return None
        return round(self.imported - self.exported, 2)


class PeriodSummary(NamedTuple):
    """Totals and the GX-local boundaries used to compute them."""

    reading: Reading
    first: datetime | None = None
    last: datetime | None = None
    missing_day: date | None = None


class Point(NamedTuple):
    timestamp: int
    imported: int
    exported: int

    def decreased(self, previous: Point) -> bool:
        return self.imported < previous.imported or self.exported < previous.exported


def valid_period(value: object) -> TypeGuard[float]:
    # GUI and MQTT clients can send an integral double as well as an integer.
    return type(value) in (int, float) and value in range(len(PERIODS))


class LocalTime(Protocol):
    def fromtimestamp(self, stamp: int) -> datetime: ...


class MeterEnergy:
    """Keep one opening reading per local date. Never integrate instantaneous W."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        source: str = "",
        zone: tzinfo | LocalTime | None = None,
    ) -> None:
        self.period = 0
        self._path = path
        self._source = source
        self._zone = zone
        self._days: dict[date, Point] = {}
        self._last: Point | None = None
        self._current: Point | None = None
        self._possible_reset: Point | None = None
        if path is not None:
            self._load()

    def _local(self, point: Point) -> datetime:
        if self._zone is not None and hasattr(self._zone, "fromtimestamp"):
            return self._zone.fromtimestamp(point.timestamp)
        return datetime.fromtimestamp(point.timestamp, self._zone)

    def _late(self, point: Point) -> bool:
        local = self._local(point)
        return local.hour * 3600 + local.minute * 60 + local.second > MIDNIGHT_GRACE

    def _load(self) -> None:
        try:
            assert self._path is not None
            data = json.loads(self._path.read_text())
            if data["version"] != 1 or data["source"] != self._source:
                return
            if not valid_period(data["period"]) or len(data["days"]) > MAX_DAYS:
                raise ValueError("invalid period or history length")
            days = {}
            last = None
            for row in data["days"]:
                point = Point(*row)
                if not all(type(n) is int and n >= 0 for n in point):
                    raise ValueError("invalid counter or timestamp")
                date = self._local(point).date()
                if last and (date <= self._local(last).date() or point.decreased(last)):
                    raise ValueError("non-monotonic history")
                days[date] = last = point
            self.period = int(data["period"])
            self._days, self._last = days, last
        except FileNotFoundError:
            pass
        except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
            LOG.warning("Ignoring unreadable Smart Meter history: %s", exc)

    def _save(self) -> None:
        if self._path is None:
            return
        data = {
            "version": 1,
            "source": self._source,
            "period": self.period,
            "days": list(self._days.values()),
        }
        try:
            tmp = NamedTemporaryFile(mode="w", dir=self._path.parent, delete=False)
            try:
                with tmp:
                    json.dump(data, tmp)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, self._path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        except OSError as exc:
            LOG.warning("Smart Meter history is only in memory: %s", exc)

    def select(self, value: object) -> bool:
        if not valid_period(value):
            return False
        if value != self.period:
            self.period = int(value)
            self._save()
        return True

    def observe(self, snapshot: Row) -> None:
        self._current = None
        if snapshot["State"] not in ("online", "partial"):
            return
        stamp = snapshot.get("LastUpdateTimestamp")
        counters = (snapshot["Energy/Import"], snapshot["Energy/Export"])
        if not stamp or any(
            v is None or not math.isfinite(v) or v < 0 for v in counters
        ):
            return
        point = Point(int(stamp), *(round(v * 100) for v in counters))
        day = self._local(point).date()
        if self._last:
            if day < self._local(self._last).date():
                # A reboot can leave the clock behind until time sync completes.
                return
            if point.decreased(self._last):
                # One spurious zero must not turn lifetime energy into today's
                # usage. Confirm a reset with a second, non-decreasing sample.
                if self._possible_reset is None or point.decreased(
                    self._possible_reset
                ):
                    self._possible_reset = point
                    return
                LOG.warning("Smart Meter counter decreased, restarting history")
                self._days.clear()
        self._possible_reset = None
        self._current = self._last = point
        if day not in self._days:
            self._days[day] = point
            cutoff = day - timedelta(days=MAX_DAYS)
            self._days = {d: p for d, p in self._days.items() if d > cutoff}
            self._save()

    def reading(self) -> Reading:
        return self.summary().reading

    def summary(self) -> PeriodSummary:
        end = self._current
        if end is None:
            return PeriodSummary(Reading())
        today = self._local(end).date()
        match PERIODS[self.period]:
            case "All time":
                return PeriodSummary(Reading(end.imported / 100, end.exported / 100))
            case "Yesterday":
                start = today - timedelta(days=1)
                end = self._days[today]
                # A delayed first sample would include some of today's energy.
                if self._late(end) or start not in self._days:
                    return PeriodSummary(Reading(), missing_day=start)
            case "This week":
                start = today - timedelta(days=today.weekday())
            case "This month":
                start = today.replace(day=1)
            case "This year":
                start = today.replace(month=1, day=1)
            case "Today":
                start = today

        first_day = next(day for day in self._days if day >= start)
        first = self._days[first_day]
        reading = Reading(
            (end.imported - first.imported) / 100,
            (end.exported - first.exported) / 100,
            first_day != start or self._late(first),
        )
        return PeriodSummary(reading, self._local(first), self._local(end))
