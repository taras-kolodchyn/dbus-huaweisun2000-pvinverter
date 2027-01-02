"""Revoke a GX observation on a signal, never construct one from a signal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING
from weakref import ref

from .gx_schema import CONTROL_FIELDS, PREFIX, SYSTEM, SETTINGS, BATTERY, VEBUS, MPPT
from .samples import GXSnapshot, number

if TYPE_CHECKING:
    from dbus.bus import BusConnection, SignalMatch

BUS = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
ITEM = "com.victronenergy.BusItem"
SELECTORS = {"/ActiveBmsService": "battery", "/VebusService": "vebus"}
PATHS = (
    frozenset(
        path
        for group in (SYSTEM, SETTINGS, BATTERY, VEBUS, MPPT)
        for key, path in group.items()
        if key in CONTROL_FIELDS or f"Mppt1/{key}" in CONTROL_FIELDS
    )
    | SELECTORS.keys()
)


LOG = logging.getLogger(__name__)
ROOT = "/Diagnostics/GXSignals/"
PROPERTIES = "PropertiesChanged"
SIGNALS = frozenset(
    ("NameOwnerChanged", "ItemsChanged", *(PROPERTIES + path for path in PATHS))
)


def diagnostics(active: frozenset[str]) -> dict[str, int]:
    return {
        "Expected": len(SIGNALS),
        "Active": len(active),
        "Complete": int(active == SIGNALS),
        **{key: int(key in active) for key in sorted(SIGNALS)},
    }


@dataclass(frozen=True, slots=True)
class Binding:
    owners: Mapping[str, str]
    fields: Mapping[tuple[str, str], str]
    selectors: Mapping[str, object]

    @classmethod
    def pin(
        cls,
        owners: Mapping[str, str],
        targets: Mapping[str, tuple[str, str]],
        services: Mapping[str, object],
    ) -> Binding:
        return cls(
            MappingProxyType(dict(owners)),
            MappingProxyType(
                {
                    address: key
                    for key, address in targets.items()
                    if key in CONTROL_FIELDS
                }
            ),
            MappingProxyType({path: services[key] for path, key in SELECTORS.items()}),
        )

    def changed(
        self, sender: str, path: str, change: object, snapshot: GXSnapshot | None
    ) -> bool:
        value = change.get("Value") if isinstance(change, Mapping) else None
        if path in self.selectors:
            return (
                sender == self.owners[PREFIX + "system"]
                and value != self.selectors[path]
            )
        key = self.fields.get((sender, path))
        if key is None:
            return False
        if key == "Soc":
            return _soc_boundary(number(value), snapshot)
        return snapshot is None or number(value) != snapshot.values.get(key)


def _soc_boundary(value: float | None, snapshot: GXSnapshot | None) -> bool:
    """Revoke on invalidation or crossing full, never trust a signal as a sample."""
    if value is None or not 0 <= value <= 100:
        return True
    previous = snapshot.values.get("Soc") if snapshot else None
    return (previous == 100) != (value == 100)


class GXEvents:
    def __init__(self, bus: BusConnection, revoke: Callable[[], None]) -> None:
        self.revoke = revoke
        self.binding: Binding | None = None
        self.sample: GXSnapshot | None = None
        self.bus = bus
        self._matches: dict[str, SignalMatch] = {}
        self._retry_at = 0.0
        self._delay = 2
        self._closed = False
        hook = getattr(bus, "call_on_disconnection", None)
        if hook:
            # dbus-python cannot unregister a disconnection hook.
            weak = ref(self)

            def disconnected(_: BusConnection) -> None:
                events = weak()
                if events is not None and not events._closed:
                    events._lost()

            hook(disconnected)

    @property
    def active(self) -> frozenset[str]:
        return frozenset(self._matches)

    def ensure(self, now: float) -> bool:
        """Retry only missing matches. Polls may still verify raw telemetry."""
        if self._closed:
            return False
        if not getattr(self.bus, "get_is_connected", lambda: True)():
            self._lost()
            return False
        missing = SIGNALS.difference(self._matches)
        if (
            missing
            and now >= self._retry_at
            and hasattr(self.bus, "add_signal_receiver")
        ):
            self._register(missing)
            self._retry_at = now + self._delay
            self._delay = min(30, self._delay * 2)
        return True

    def _register(self, missing: frozenset[str]) -> None:
        for key in sorted(missing):
            callback, rule = self._rule(key)
            options = {} if key == "NameOwnerChanged" else {"sender_keyword": "sender"}
            try:
                match = self.bus.add_signal_receiver(callback, **rule, **options)
                if not callable(getattr(match, "remove", None)):
                    raise RuntimeError("No D-Bus signal match")
                self._matches[key] = match
            except Exception:
                # A daemon may reject AddMatch after the local receiver was added.
                remove = getattr(self.bus, "remove_signal_receiver", None)
                if remove:
                    try:
                        remove(callback, **rule)
                    except Exception:
                        LOG.debug("Could not remove rejected GX match", exc_info=True)
        remaining = SIGNALS.difference(self._matches)
        if remaining and (self._delay == 2 or missing != remaining):
            LOG.warning("Missing GX subscriptions: %s", ", ".join(sorted(remaining)))
        elif not remaining and self._delay > 2:
            LOG.info("GX subscriptions restored")

    def _rule(self, key: str) -> tuple[Callable[..., None], dict[str, str]]:
        if key == "NameOwnerChanged":
            return self.owner_changed, dict(
                path=BUS_PATH, bus_name=BUS, dbus_interface=BUS, signal_name=key
            )
        if key == "ItemsChanged":
            return self.items_changed, dict(
                path="/", dbus_interface=ITEM, signal_name=key
            )
        path = key.removeprefix(PROPERTIES)
        return partial(self.changed, path), dict(
            path=path, dbus_interface=ITEM, signal_name=PROPERTIES
        )

    def _release(self) -> None:
        self.binding = self.sample = None
        matches, self._matches = self._matches, {}
        for match in matches.values():
            try:
                match.remove()
            except Exception:
                LOG.debug("GX match already gone", exc_info=True)

    def _lost(self) -> None:
        self._release()
        self._retry_at = 0.0
        self._delay = 2
        self.revoke()

    def close(self) -> None:
        self._closed = True
        self._release()

    def owner_changed(self, name: str, old: str, new: str) -> None:
        if self.binding and (
            name in self.binding.owners or name.startswith(PREFIX + "solarcharger.")
        ):
            self.revoke()

    def items_changed(self, changes: object, sender: str) -> None:
        if isinstance(changes, Mapping):
            for path in PATHS.intersection(changes):
                self.changed(path, changes[path], sender)

    def changed(self, path: str, change: object, sender: str) -> None:
        if self.binding and self.binding.changed(sender, path, change, self.sample):
            self.revoke()
