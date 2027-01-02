"""Offline recovery model. All inputs are supplied by the simulation clock."""

from __future__ import annotations

import json
from typing import NamedTuple, TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any
    from simulation_types import Row

ESS_TIMEOUT = 60
TIMER_MODES = ("write", "read", "disconnect", "retain")
DEVICE_TIMERS = (10, 30, 60, 90, 120)
RESTORE_ORDER = ("40126", "42019", "42014")
TRIAL_ORIGINAL = {"40125": 1000, "40126": 30000, "42014": 0, "42017": 500, "42019": 0}


class Plan(NamedTuple):
    target_watts: int | None
    command_watts: int | None
    state: str


def validate_timer(seconds: int, *, allow_zero: bool = False) -> int:
    if type(seconds) is not int or (
        seconds not in DEVICE_TIMERS and not (allow_zero and seconds == 0)
    ):
        raise ValueError("Unsupported device timer")
    return seconds


def observation_seconds(timer: int) -> int:
    return max(120, validate_timer(timer) + 30)


class Watchdog:
    """Independent clock. Missing driver heartbeats latch a takeover."""

    def __init__(self, now: int = 0) -> None:
        self.last = now
        self.takeover = False

    def tick(self, now: int, heartbeat: bool) -> bool:
        # A late heartbeat cannot revive the old owner after three missed ticks.
        if now < self.last or now > self.last + 3:
            self.takeover = True
        if heartbeat and not self.takeover:
            self.last = now
        return self.takeover


class Recovery:
    """Verify a serialized intent and propose at most one release per register.

    The ESS model owns only the watt limit. A timer trial also owns the two
    temporary configuration changes. Both use a simulation clock that survives
    replacement of the controller. No hardware calls are available here.
    """

    action: tuple[str, int] | None
    last_sample: tuple[int, Row] | None

    @staticmethod
    def checkpoint(
        device: str,
        ceiling: int,
        limit: int,
        now: int,
        device_ttl: int = 10,
        *,
        trial: bool = False,
        allow_zero: bool = False,
    ) -> str:
        original = TRIAL_ORIGINAL if trial else {"40126": ceiling}
        return json.dumps(
            dict(
                device=device,
                original=original,
                limit=limit,
                sent=now,
                ttl=validate_timer(device_ttl, allow_zero=allow_zero and not trial),
                released={},
            )
        )

    def __init__(
        self,
        record: str | None,
        device: str,
        ceiling: int,
        confirmation_seconds: int = 3,
        device_ttl: int = 10,
        *,
        trial: bool = False,
        allow_zero: bool = False,
    ) -> None:
        self.record = record
        self.grace = confirmation_seconds
        self.last_sample = None
        self.action = None
        self.blocked = True
        validate_timer(device_ttl, allow_zero=allow_zero and not trial)
        # Do not keep an ESS request alive while awaiting confirmation. Bound
        # the separate recovery window even when a limit is retained forever.
        self.max_age = (
            observation_seconds(device_ttl) + 15
            if trial
            else max(ESS_TIMEOUT, device_ttl + 10)
        )
        original = TRIAL_ORIGINAL if trial else {"40126": ceiling}
        try:
            if record is None:
                raise ValueError("Missing checkpoint")
            entry = json.loads(record)
            cap = entry["limit"]
            sent = entry["sent"]
            released = entry["released"]
            if not (
                entry["device"] == device
                and entry["original"] == original
                and all(type(v) is int for v in entry["original"].values())
                and original["40126"] == ceiling
                and type(cap) is int
                and 0 <= cap < ceiling
                and (not trial or 900 <= cap <= 13500)
                and type(sent) is int
                and sent >= 0
                and type(entry["ttl"]) is int
                and entry["ttl"] == device_ttl
                and isinstance(released, dict)
                and all(
                    key in RESTORE_ORDER
                    and key in original
                    and type(at) is int
                    and sent <= at
                    for key, at in released.items()
                )
            ):
                return
            self.entry = entry
            self.original = original
            self.order = RESTORE_ORDER if trial else ("40126",)
            active = {**original, "40126": cap}
            if trial:
                active.update({"42014": 1, "42019": device_ttl})
            # Only an ordered prefix of changes may have returned already.
            self.states = [active]
            for key in self.order:
                self.states.append({**self.states[-1], key: original[key]})
            self.blocked = False
        except (KeyError, TypeError, ValueError):
            return

    def _valid(self, now: int, values: Row) -> bool:
        if not (
            isinstance(values, dict)
            and values.keys() == self.original.keys()
            and all(type(v) is int for v in values.values())
        ):
            return False
        sent = self.entry["sent"]
        if type(now) is not int or not 0 <= now - sent <= self.max_age:
            return False
        if self.last_sample and now <= self.last_sample[0]:
            return False
        # A previously released register must stay at the original value
        # once a later release has been attempted.
        earliest = 0
        previous = sent
        for index, key in enumerate(self.order):
            if key in self.entry["released"]:
                released = self.entry["released"][key]
                if not previous <= released <= now:
                    return False
                previous, earliest = released, index
        return values in self.states[earliest:]

    def tick(self, now: int, observed: Any) -> Plan:
        self.action = None
        if self.record is None and not self.blocked:
            return Plan(None, None, "restored")
        if observed is None:
            self.last_sample = None
            return Plan(None, None, "offline")
        values = {"40126": observed} if type(observed) is int else observed
        if self.blocked or not self._valid(now, values):
            self.blocked = True
            self.record = json.dumps({"blocked": True})
            return Plan(None, None, "conflict")

        consecutive = self.last_sample == (now - 1, values)
        self.last_sample = (now, values.copy())
        if now - self.entry["sent"] < self.grace:
            return Plan(None, None, "checking")
        released = self.entry["released"]
        if consecutive:
            if values == self.original:
                self.record = None
                return Plan(None, None, "restored")
            key = next(k for k in self.order if values[k] != self.original[k])
            if key not in released:
                # The caller saves the new record before applying the action.
                released[key] = now
                self.record = json.dumps(self.entry)
                value = self.original[key]
                self.action = (key, value)
                if key == "40126":
                    return Plan(value, value, "restore")
                return Plan(None, None, "restore-" + key)
        if released:
            pending = any(
                values[k] != self.original[k] and now - at >= 5
                for k, at in released.items()
            )
            return Plan(None, None, "restore-unverified" if pending else "restoring")
        return Plan(None, None, "checking")
