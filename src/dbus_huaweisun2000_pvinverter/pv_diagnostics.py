"""Read-only, optional diagnostics. State belongs to one inverter and PV layout."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .health_alarms import Alerts, describe
from .string_health import (
    MAX_GAP,
    Evidence,
    compare,
    declining,
    finite,
    groups,
    observe,
)

LOG = logging.getLogger(__name__)
CONFIG = Path("/data/dbus-huaweisun2000-diagnostics.json")
HISTORY = Path("/data/dbus-huaweisun2000-health.json")
ROOT = "/Diagnostics/"
Row = dict[str, Any]


@dataclass(frozen=True)
class Sample:
    # Timestamp of the PV block, not of the most recent call to getData.
    stamp: float | None
    status: int | None
    strings: list[tuple[float | None, float | None]]
    efficiency: float | None
    temperature: float | None
    resistance: float | None
    alerts: Alerts | None
    compare_allowed: bool = True


def valid_history(days: list[Row], events: list[list[Any]], active: list[str]) -> bool:
    if not all(isinstance(v, list) for v in (days, events, active)):
        return False
    if len(days) > 3 or len(events) > 32 or len(active) > 64:
        return False
    last = None
    for day in days:
        key = date.fromisoformat(day["date"])
        if last and (key - last).days != 1:
            return False
        last = key
        peak = day["max"]
        if peak is not None and not (finite(peak) and -100 <= peak <= 200):
            return False
        if not isinstance(day["stats"], dict):
            return False
        for name, totals in day["stats"].items():
            if (
                name not in {"iso", *(str(n) for n in range(1, 25))}
                or not isinstance(totals, list)
                or len(totals) != 3
                or not all(finite(n) and n >= 0 for n in totals)
            ):
                return False
    return all(isinstance(c, str) and len(c) <= 10 for c in active) and all(
        type(t) is int and isinstance(c, str) and len(c) <= 10 and type(on) is bool
        for t, c, on in events
    )


class Monitor:
    def __init__(
        self,
        profile: Row,
        *,
        source: str,
        zone: Any = None,
        path: Path | None = None,
        language: str | None = None,
    ) -> None:
        self.groups = groups(profile)
        self.alarms = profile.get("alarms", False)
        self.zone = zone
        self.language = language
        self.identity = [source, str(zone), profile]
        self.path = path
        self.days: list[Row] = []
        self.events: list[list[Any]] = []
        self.active: list[str] = []
        self._saved: float | None = None
        self._previous: dict[int, Evidence] = {}
        self._last_iso: tuple[float, float] | None = None
        self._last_wall: float | None = None
        self._last_stamp: float | None = None
        self._states: dict[int, tuple[str, float | None]] = {}
        self._load()

    def _load(self) -> None:
        if self.path is None:
            return
        try:
            saved = json.loads(self.path.read_text())
            if saved["id"] != self.identity or saved["version"] != 1:
                return
            days, events, active = saved["days"], saved["events"], saved["active"]
            if not valid_history(days, events, active):
                raise ValueError("invalid history")
            self.days, self.events, self.active = days, events, active
        except FileNotFoundError:
            pass
        except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
            LOG.warning("Ignoring unreadable inverter diagnostics history: %s", exc)

    def _save(self, now: float, changed: bool) -> None:
        if self.path is None or (
            not changed and self._saved is not None and 0 <= now - self._saved < 300
        ):
            return
        self._saved = now
        tmp_path = None
        try:
            with NamedTemporaryFile("w", dir=self.path.parent, delete=False) as f:
                tmp_path = Path(f.name)
                json.dump(
                    dict(
                        version=1,
                        id=self.identity,
                        days=self.days,
                        events=self.events,
                        active=self.active,
                    ),
                    f,
                    allow_nan=False,
                )
                f.flush()
                os.fsync(f.fileno())
            tmp_path.replace(self.path)
        except OSError as exc:
            LOG.warning("Cannot save inverter diagnostics: %s", exc)
            if tmp_path:
                tmp_path.unlink(missing_ok=True)

    def _reset(self) -> None:
        self._previous.clear()
        self._states.clear()
        self._last_stamp = None
        self._last_iso = None

    def _today(self, day: date) -> bool:
        if self.days:
            distance = (day - date.fromisoformat(self.days[-1]["date"])).days
            if not distance:
                return False
            if distance != 1:
                self.days.clear()
        self._reset()
        self.days = self.days[-2:] + [dict(date=day.isoformat(), max=None, stats={})]
        return True

    def _stats(self, name: str) -> list[float]:
        stats: dict[str, list[float]] = self.days[-1]["stats"]
        return stats.setdefault(name, [0.0, 0.0, 0.0])

    def _trend(self, name: str, threshold: float) -> int:
        return declining([d["stats"].get(name, [0]) for d in self.days], threshold)

    def _alarms(self, row: Row, sample: Sample | None, now: float) -> bool:
        alerts = sample.alerts if sample else None
        codes = alerts.codes() if alerts else None
        fault = alerts.fault if alerts else None
        # A partial scan may reveal a new alarm. Only a complete scan can
        # clear an earlier one, including a fault known only from 32090.
        observed = list(codes or ())
        if fault and str(fault) not in observed:
            observed.append(str(fault))
        active = observed.copy()
        if codes is None or fault is None:
            active.extend(c for c in self.active if c not in observed)
        changed = set(active) != set(self.active)
        if changed:
            for code in self.active:
                if code not in active:
                    self.events.append([int(now), code, False])
            for code in active:
                if code not in self.active:
                    self.events.append([int(now), code, True])
            self.active = active[:64]
            self.events = self.events[-32:]
        uk = (self.language or "").lower().replace("_", "-").split("-")[0] == "uk"
        message = describe(codes, fault, uk)
        if not self.alarms:
            message = "Опитування аварій вимкнено" if uk else "Alarm polling disabled"
        row.update(
            {
                "Health/ActiveCodes": None if codes is None else ",".join(observed),
                "Health/FaultCode": fault,
                "Health/Message": message,
                "Health/History": json.dumps(self.events, separators=(",", ":")),
                "Health/AlarmTimestamp": alerts.timestamp if alerts else None,
            }
        )
        return changed

    def _strings(self, row: Row, sample: Sample | None, minute: int) -> None:
        readings = sample.strings if sample else []
        stamp = sample.stamp if sample else None
        powers: dict[int, float | None] = {}
        for i in range(1, 25):
            v, a = readings[i - 1] if i <= len(readings) else (None, None)
            v = v if v is not None and finite(v) and 0 <= v < 3276.7 else None
            a = a if a is not None and finite(a) and 0 <= a < 327.67 else None
            watts = round(v * a, 3) if v is not None and a is not None else None
            powers[i] = watts
            prefix = f"Strings/{i}/"
            row[prefix + "Voltage"] = v
            row[prefix + "Current"] = a
            row[prefix + "Power"] = watts
            row[prefix + "State"] = "unassigned" if watts is not None else "missing"

        eligible = (
            sample is not None
            and sample.status == 512
            and sample.compare_allowed
            and stamp is not None
        )
        if not eligible:
            self._previous.clear()
            self._states.clear()
        for group in self.groups:
            reference = compare(group, powers, minute) if eligible else None
            for i, rated in zip(group.inputs, group.wp):
                prefix = f"Strings/{i}/"
                watts = powers[i]
                totals = self._stats(str(i))
                if reference is None or watts is None or stamp is None:
                    self._previous.pop(i, None)
                    self._states[i] = ("missing" if watts is None else "excluded", None)
                elif self._last_stamp != stamp:
                    entry, state = observe(
                        self._previous.get(i), stamp, reference, rated, watts, totals
                    )
                    self._previous[i] = entry
                    self._states[i] = (state, round(entry.ratio, 4))
                state, ratio = self._states.get(i, ("excluded", None))
                row[prefix + "State"] = state
                row[prefix + "Ratio"] = ratio
                row[prefix + "LostKWhToday"] = round(totals[2], 6)
                row[prefix + "ComparedSecondsToday"] = int(totals[0])
                row[prefix + "Declining"] = self._trend(str(i), 0.10)
        self._last_stamp = stamp

    def update(self, sample: Sample | None, now: float) -> Row:
        local = (
            self.zone.fromtimestamp(now)
            if hasattr(self.zone, "fromtimestamp")
            else datetime.fromtimestamp(now, self.zone)
        )
        changed = self._today(local.date())
        if self._last_wall is not None and not 0 < now - self._last_wall <= MAX_GAP:
            self._reset()
        self._last_wall = now
        today = self.days[-1]
        temp = sample.temperature if sample else None
        iso = sample.resistance if sample else None
        if temp is not None and (today["max"] is None or temp > today["max"]):
            today["max"] = temp
        if sample is not None and iso is not None and sample.status == 512:
            if self._last_iso is not None:
                prior, old = self._last_iso
                stats = self._stats("iso")
                stats[0] += now - prior
                stats[1] += (now - prior) * (iso + old) / 2
            self._last_iso = (now, iso)
        else:
            self._last_iso = None
        row = {
            "Health/Temperature": temp,
            "Health/TemperatureMaxToday": today["max"],
            "Health/Day": today["date"],
            "Health/InsulationMOhm": iso,
            "Health/InsulationDeclining": self._trend("iso", 0.20),
            "Health/Efficiency": sample.efficiency if sample else None,
        }
        self._strings(row, sample, local.hour * 60 + local.minute)
        alerts_changed = self._alarms(row, sample, now)
        self._save(now, changed or alerts_changed)
        return row


def configured(settings: Any, serial: str) -> Monitor | None:
    """An absent or malformed opt-in file must leave ordinary polling intact."""
    try:
        profile = json.loads(CONFIG.read_text())
        groups(profile)
        zone = settings.get_meter_timezone()
        device = (
            serial
            if serial and serial.lower() not in ("x", "unknown", "none")
            else None
        )
        source = f"{device}/{settings.get('modbus_unit')}"
        return Monitor(
            profile, zone=zone, source=source, path=HISTORY if device else None
        )
    except FileNotFoundError:
        return None
    except (OSError, TypeError, ValueError, OverflowError) as exc:
        LOG.warning("Ignoring invalid PV diagnostics configuration: %s", exc)
        return None
