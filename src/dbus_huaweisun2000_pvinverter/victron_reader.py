"""Bounded, asynchronous reads on the driver's existing GX settings connection."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from .telemetry import Row
from .gx_schema import (
    FIELDS as FIELDS,
    PREFIX as PREFIX,
    SYSTEM as SYSTEM,
    SETTINGS as SETTINGS,
    BATTERY as BATTERY,
    VEBUS as VEBUS,
    MPPT as MPPT,
)
from .samples import GXSnapshot

if TYPE_CHECKING:
    from dbus.bus import BusConnection

__all__ = [
    "FIELDS",
    "PREFIX",
    "SYSTEM",
    "SETTINGS",
    "BATTERY",
    "VEBUS",
    "MPPT",
    "VictronReader",
]

Requests = dict[str, tuple[str, str]]
Completion = Callable[[Row | None, Row | None], None]
_BUS = "org.freedesktop.DBus"
_BUS_PATH = "/org/freedesktop/DBus"
_DISCOVERY = {
    "Names": (_BUS, _BUS_PATH),
    "battery": (PREFIX + "system", "/ActiveBmsService"),
    "vebus": (PREFIX + "system", "/VebusService"),
}


def _owner_queries(paths: Requests) -> Requests:
    # An empty path represents the bus daemon's GetNameOwner(name) call.
    return {name: (name, "") for name, _ in paths.values()}


def _valid_names(services: Row) -> bool:
    names = services.get("Names")
    return isinstance(names, (list, tuple)) and all(isinstance(n, str) for n in names)


def _requests(services: Row) -> Requests:
    names = services.get("Names") or ()
    groups = [(PREFIX + "system", SYSTEM), (PREFIX + "settings", SETTINGS)]
    for family, paths in (("battery", BATTERY), ("vebus", VEBUS)):
        name = services.get(family)
        if (
            isinstance(name, str)
            and name.startswith(PREFIX + family + ".")
            and name in names
        ):
            groups.append((name, paths))
    chargers = sorted(n for n in names if n.startswith(PREFIX + "solarcharger."))
    if len(chargers) == 2:
        for index, name in enumerate(chargers, 1):
            groups.append((name, {f"Mppt{index}/{k}": v for k, v in MPPT.items()}))
    return {key: (name, path) for name, paths in groups for key, path in paths.items()}


class VictronReader:
    """One poll at a time, no introspection, writes, or persistent device cache."""

    def __init__(
        self, bus: BusConnection, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.bus = bus
        self.clock = clock
        self.started: float | None = None
        self.snapshot: GXSnapshot | None = None
        self._batch = 0
        self._binding: Row | None = None

    def poll(self, on_result: Callable[[], None]) -> None:
        now = self.clock()
        if self.started is not None and now - self.started < 2:
            return
        expired = self.started is not None and self.snapshot is not None
        self._batch += 1
        batch = self._batch
        self.started = now
        if expired:
            # Clear a held limit before waiting for the next bus reply.
            self.snapshot = None
            self._binding = None
            on_result()

        def finish(data: Row | None, owners: Row | None = None) -> None:
            self.snapshot = None
            if data is not None and 0 <= self.clock() - now <= 2:
                if self._binding is None or self._binding == owners:
                    self.snapshot = GXSnapshot.capture(now, data)
                self._binding = owners
            else:
                self._binding = None
            self.started = None
            on_result()

        self._request(
            batch, _DISCOVERY, lambda services: self._collect(batch, services, finish)
        )

    def _collect(
        self,
        batch: int,
        services: Row,
        finish: Completion,
    ) -> None:
        if not _valid_names(services):
            finish(None, None)
            return
        paths = _requests(services)
        queries = _owner_queries(paths)

        def pinned(owners: Row) -> None:
            if not all(
                isinstance(v, str) and v.startswith(":") for v in owners.values()
            ):
                finish(None, None)
                return
            # Never let D-Bus silently route a measurement to a replacement.
            targets = {k: (owners[name], path) for k, (name, path) in paths.items()}

            def verify(data: Row) -> None:
                self._verify(batch, services, owners, data, finish)

            self._request(batch, targets, verify)

        self._request(batch, queries, pinned)

    def _verify(
        self, batch: int, services: Row, owners: Row, data: Row, finish: Completion
    ) -> None:
        paths = _requests(services)

        def checked(after: Row) -> None:
            stable = (
                _valid_names(after)
                and after["battery"] == services["battery"]
                and after["vebus"] == services["vebus"]
                and _requests(after) == paths
                and all(after[k] == owner for k, owner in owners.items())
            )
            finish(data if stable else None, owners)

        self._request(batch, {**_DISCOVERY, **_owner_queries(paths)}, checked)

    def _request(
        self, batch: int, paths: Requests, done: Callable[[Row], None]
    ) -> None:
        data: Row = {}

        def received(key: str, value: object) -> None:
            if batch != self._batch or self.started is None or key in data:
                return
            data[key] = value
            if len(data) == len(paths):
                done(data)

        for key, (service, path) in paths.items():
            signature = ""
            args: tuple[str, ...] = ()
            if not path:
                signature, args = "s", (service,)
                service, path, interface, method = _BUS, _BUS_PATH, _BUS, "GetNameOwner"
            elif key == "Names":
                interface, method = _BUS, "ListNames"
            else:
                interface, method = "com.victronenergy.BusItem", "GetValue"
            try:
                self.bus.call_async(
                    service,
                    path,
                    interface,
                    method,
                    signature,
                    args,
                    lambda value, k=key: received(k, value),
                    lambda error, k=key: received(k, None),
                    timeout=0.8,
                )
            except Exception:
                received(key, None)
