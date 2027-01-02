"""Build an immutable GX request plan and validate both observations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .gx_schema import PREFIX, SETTINGS, SYSTEM, BATTERY, VEBUS, MPPT, CONTROL_FIELDS
from .samples import number
from .telemetry import Row

Requests = dict[str, tuple[str, str]]


def _valid_names(services: Row) -> bool:
    names = services.get("Names")
    return isinstance(names, (list, tuple)) and all(isinstance(n, str) for n in names)


def request_paths(services: Row) -> Requests:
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


@dataclass(frozen=True, slots=True)
class GXPlan:
    paths: Mapping[str, tuple[str, str]]
    battery: object
    vebus: object

    @classmethod
    def capture(cls, services: Row) -> GXPlan | None:
        if not _valid_names(services):
            return None
        return cls(
            MappingProxyType(request_paths(services)),
            services["battery"],
            services["vebus"],
        )

    def targets(self, owners: Mapping[str, str]) -> Requests:
        return {k: (owners[name], path) for k, (name, path) in self.paths.items()}

    def stable(self, owners: Mapping[str, str], data: Row, after: Row) -> bool:
        return (
            self == GXPlan.capture(after)
            and all(after[k] == owner for k, owner in owners.items())
            and all(
                number(data[k]) == number(after[k])
                for k in CONTROL_FIELDS.intersection(self.paths)
            )
        )
