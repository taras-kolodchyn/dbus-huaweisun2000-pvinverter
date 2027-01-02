"""Group only allow-listed Venus subtrees on pinned unique D-Bus owners."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .gx_events import ITEM
from .gx_plan import Requests

if TYPE_CHECKING:
    from dbus.bus import BusConnection

Address = tuple[str, str]
Receive = Callable[[str, object], None]
# None means that this owner does not implement the tree contract. Cache
# only the field count, never measurements. A sparse second pass may be
# cheaper as individual reads even when the first pass benefits from batching.
Widths = dict[Address, int | None]
MAX_FIELDS_PER_REQUESTED = 4
# GetValue on a VeDbusTreeExport returns a flat dictionary of relative paths.
# Avoid root reads, including on the settings service.
_TREES = (
    "/Dc/Battery",
    "/DynamicEss",
    "/Settings/CGwacs",
    "/Settings/SystemSetup",
    "/Ac",
    "/Dc/0",
)
_UNSUPPORTED = {
    "org.freedesktop.DBus.Error.UnknownObject",
    "org.freedesktop.DBus.Error.UnknownMethod",
    "org.freedesktop.DBus.Error.UnknownInterface",
}


def split_requests(
    paths: Requests, widths: Widths
) -> tuple[Requests, dict[Address, Requests]]:
    leaves: Requests = {}
    groups: dict[Address, Requests] = {}
    for key, (owner, path) in paths.items():
        tree = next((root for root in _TREES if path.startswith(root + "/")), "")
        if tree and owner.startswith(":"):
            groups.setdefault((owner, tree), {})[key] = (owner, path)
        else:
            leaves[key] = (owner, path)
    for address, members in list(groups.items()):
        width = widths.get(address, 0)
        if (
            len(members) == 1
            or width is None
            or width > MAX_FIELDS_PER_REQUESTED * len(members)
        ):
            leaves.update(groups.pop(address))
    return leaves, groups


def _unpack(path: str, members: Requests, value: object) -> dict[str, object] | None:
    """Never splice a partial tree into a newer scalar observation."""
    if not isinstance(value, Mapping):
        return None
    fields = {key: leaf[len(path) + 1 :] for key, (_, leaf) in members.items()}
    if not all(k in value for k in fields.values()):
        return None
    return {key: value[relative] for key, relative in fields.items()}


@dataclass(slots=True)
class TreeRead:
    address: Address
    members: Requests
    current: Callable[[], bool]
    received: Receive
    widths: Widths
    fallback: Callable[[], None]
    reject: Callable[[], None]
    _complete: bool = False

    def _claim(self) -> bool:
        if self._complete or not self.current():
            return False
        self._complete = True
        return True

    def _reply(self, value: object) -> None:
        if not self._claim():
            return
        data = _unpack(self.address[1], self.members, value)
        if data is None:
            self.widths[self.address] = None
            self.reject()
            return
        assert isinstance(value, Mapping)
        self.widths[self.address] = len(value)
        for key, item in data.items():
            self.received(key, item)

    def _error(self, exc: Exception) -> None:
        if not self._claim():
            return
        if getattr(exc, "get_dbus_name", lambda: None)() in _UNSUPPORTED:
            self.widths[self.address] = None
            self.fallback()
        else:
            self.reject()

    def start(self, bus: BusConnection) -> None:
        owner, path = self.address
        try:
            bus.call_async(
                owner,
                path,
                ITEM,
                "GetValue",
                "",
                (),
                self._reply,
                self._error,
                timeout=0.8,
            )
        except Exception as exc:
            self._error(exc)
