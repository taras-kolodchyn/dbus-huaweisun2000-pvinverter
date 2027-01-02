"""Revoke a GX observation on a signal, never construct one from a signal."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
import logging
from types import MappingProxyType
from typing import TYPE_CHECKING

from .gx_schema import CONTROL_FIELDS, PREFIX, SYSTEM, SETTINGS, BATTERY, VEBUS, MPPT
from .samples import GXSnapshot, number

if TYPE_CHECKING:
    from dbus.bus import BusConnection

BUS = "org.freedesktop.DBus"
BUS_PATH = "/org/freedesktop/DBus"
ITEM = "com.victronenergy.BusItem"
SELECTORS = {"/ActiveBmsService": "battery", "/VebusService": "vebus"}
# SOC moves normally during charging. Validate it in the two reads, without
# restarting qualification on every fractional update.
WATCH = CONTROL_FIELDS - {"Soc"}
PATHS = (
    frozenset(
        path
        for group in (SYSTEM, SETTINGS, BATTERY, VEBUS, MPPT)
        for key, path in group.items()
        if key in WATCH or f"Mppt1/{key}" in WATCH
    )
    | SELECTORS.keys()
)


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
                {address: key for key, address in targets.items() if key in WATCH}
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
        return snapshot is None or number(value) != snapshot.values.get(key)


class GXEvents:
    def __init__(self, bus: BusConnection, revoke: Callable[[], None]) -> None:
        self.revoke = revoke
        self.binding: Binding | None = None
        self.sample: GXSnapshot | None = None
        listen = getattr(bus, "add_signal_receiver", None)
        if listen is None:
            return
        try:
            listen(
                self.owner_changed,
                path=BUS_PATH,
                bus_name=BUS,
                dbus_interface=BUS,
                signal_name="NameOwnerChanged",
            )
            listen(
                self.items_changed,
                path="/",
                dbus_interface=ITEM,
                signal_name="ItemsChanged",
                sender_keyword="sender",
            )
            for path in sorted(PATHS):
                listen(
                    partial(self.changed, path),
                    path=path,
                    dbus_interface=ITEM,
                    signal_name="PropertiesChanged",
                    sender_keyword="sender",
                )
        except Exception:
            logging.getLogger(__name__).warning(
                "GX signal coverage limited, retaining poll verification"
            )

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
