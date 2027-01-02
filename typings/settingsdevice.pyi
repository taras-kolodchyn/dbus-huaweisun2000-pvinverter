from typing import Any, Callable
from dbus.bus import BusConnection

class SettingsDevice:
    def __init__(
        self,
        *,
        bus: BusConnection,
        supportedSettings: dict[str, list[Any]],
        eventCallback: Callable[[str, Any, Any], None],
    ) -> None: ...
    def __getitem__(self, name: str) -> Any: ...
    def __setitem__(self, name: str, value: Any) -> None: ...
    def addSettings(self, settings: dict[str, list[Any]]) -> None: ...
