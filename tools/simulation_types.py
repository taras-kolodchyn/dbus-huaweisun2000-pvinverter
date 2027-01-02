"""Types shared by offline tools. Imported only by static checkers."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Protocol, TYPE_CHECKING

from dbus_huaweisun2000_pvinverter.power_limiter import Decision

if TYPE_CHECKING:
    from dbus.bus import BusConnection
    from ess_timed_site import TimedModel
    from simulate_dbus_power_limit import PowerLimitModel

# Rows come from JSON and dynamic Venus paths. Physical inputs are typed separately.
Row = dict[str, Any]
Phases = tuple[float, ...]
ShadowSample = tuple[float, Row, Row, float, Row, int]
Windows = Sequence[tuple[float, float | None]]
Bundle = tuple[Row, Row, Row | None]
Event = tuple[int, float | None, float | None]
Tick = tuple[int, float | None, float, Decision]


Events = list[tuple[int, int, Callable[..., Any], tuple[Any, ...]]]


class LabSite(Protocol):
    """Synthetic site accepted by the private D-Bus harness."""

    def register(
        self, address: str, client: BusConnection, server: BusConnection
    ) -> None: ...
    def request(self, second: int, value: Any, accepted: bool) -> None: ...
    def publish(self, model: PowerLimitModel | TimedModel) -> None: ...
    def sample(self, second: int, power: float, available: float) -> Any: ...
    def close(self) -> None: ...
