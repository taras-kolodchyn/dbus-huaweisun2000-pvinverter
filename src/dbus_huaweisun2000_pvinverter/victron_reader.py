"""Bounded, asynchronous reads on the driver's existing GX settings connection."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from .gx_batch import Address, Receive, TreeRead, Widths, split_requests
from .gx_events import (
    BUS as _BUS,
    BUS_PATH as _BUS_PATH,
    ITEM as _ITEM,
    Binding,
    GXEvents,
    SELECTORS,
)
from .gx_plan import GXPlan, Requests, request_paths as _requests
from .telemetry import Row
from .gx_schema import (
    CONTROL_FIELDS,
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
    "_requests",  # Older standalone Venus snapshot tools import this name.
]

Completion = Callable[[Row | None, Binding | None], None]
_DISCOVERY = {
    "Names": (_BUS, _BUS_PATH),
    **{key: (PREFIX + "system", path) for path, key in SELECTORS.items()},
}


def _owner_queries(paths: Mapping[str, tuple[str, str]]) -> Requests:
    # An empty path represents the bus daemon's GetNameOwner(name) call.
    return {name: (name, "") for name, _ in paths.values()}


class VictronReader:
    """One poll at a time, no introspection, writes, or persistent device cache."""

    def __init__(
        self,
        bus: BusConnection,
        clock: Callable[[], float] = time.monotonic,
        *,
        grouped: bool = True,
    ) -> None:
        self.bus = bus
        self._grouped = grouped
        self._widths: Widths = {}
        self.clock = clock
        self.started: float | None = None
        self.snapshot: GXSnapshot | None = None
        self._batch = 0
        self._binding: Binding | None = None
        self._notify: Callable[[], None] | None = None
        self._events = GXEvents(bus, self._revoke)

    @property
    def signals(self) -> frozenset[str]:
        return self._events.active

    def close(self) -> None:
        self._notify = None
        self._events.close()
        self._revoke()

    def _revoke(self) -> None:
        self._events.binding = self._events.sample = None
        self._batch += 1
        self.started = self.snapshot = self._binding = None
        if self._notify is not None:
            self._notify()

    def poll(self, on_result: Callable[[], None]) -> None:
        now = self.clock()
        if self.started is not None and now - self.started < 2:
            return
        previous = self.signals
        if not self._events.ensure(now):
            return
        if self.signals != previous:
            # A sample taken in the gap cannot qualify after re-registration.
            self.snapshot = self._binding = self._events.sample = None
        expired = self.started is not None and self.snapshot is not None
        self._batch += 1
        batch = self._batch
        self._notify = on_result
        self.started = now
        if expired:
            # Clear a held limit before waiting for the next bus reply.
            self.snapshot = None
            self._binding = None
            on_result()

        def finish(data: Row | None, binding: Binding | None = None) -> None:
            self.snapshot = None
            if data is not None and 0 <= self.clock() - now <= 2:
                if self._binding is None or self._binding == binding:
                    self.snapshot = GXSnapshot.capture(now, data)
                self._binding = binding
            else:
                self._binding = None
            self.started = None
            self._events.sample = self.snapshot
            if self.snapshot is None:
                self._events.binding = None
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
        plan = GXPlan.capture(services)
        if plan is None:
            finish(None, None)
            return
        queries = _owner_queries(plan.paths)

        def pinned(owners: Row) -> None:
            if not all(
                isinstance(v, str) and v.startswith(":") for v in owners.values()
            ):
                finish(None, None)
                return
            # Never let D-Bus silently route a measurement to a replacement.
            targets = plan.targets(owners)
            self._widths = {
                addr: width
                for addr, width in self._widths.items()
                if addr[0] in owners.values()
            }
            binding = Binding.pin(owners, targets, services)
            self._events.binding = binding
            controls = {k: v for k, v in targets.items() if k in CONTROL_FIELDS}
            final = {**_DISCOVERY, **queries, **controls}

            def verify(data: Row) -> None:
                def checked(after: Row) -> None:
                    valid = plan.stable(
                        binding.owners, data, after
                    ) and not self._left_full(data)
                    finish(data if valid else None, binding)

                self._request(batch, final, checked)

            self._request(batch, targets, verify)

        self._request(batch, queries, pinned)

    def _left_full(self, data: Row) -> bool:
        # A missed full -> charging signal must not release the previous hold.
        return (
            self.snapshot is not None
            and self.snapshot.values["Soc"] == 100
            and data["Soc"] != 100
        )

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

        leaves, trees = (
            split_requests(paths, self._widths) if self._grouped else (paths, {})
        )
        for address, members in trees.items():
            self._tree(batch, address, members, received)
            if self.started is None:
                return  # Synchronous dispatch failure already revoked the batch.
        self._leaves(leaves, received)

    def _tree(
        self, batch: int, address: Address, members: Requests, received: Receive
    ) -> None:
        TreeRead(
            address,
            members,
            current=lambda: batch == self._batch and self.started is not None,
            received=received,
            widths=self._widths,
            fallback=lambda: self._leaves(members, received),
            reject=self._revoke,
        ).start(self.bus)

    def _leaves(self, paths: Requests, received: Receive) -> None:
        for key, (service, path) in paths.items():
            signature = ""
            args: tuple[str, ...] = ()
            if not path:
                signature, args = "s", (service,)
                service, path, interface, method = _BUS, _BUS_PATH, _BUS, "GetNameOwner"
            elif key == "Names":
                interface, method = _BUS, "ListNames"
            else:
                interface, method = _ITEM, "GetValue"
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
