"""Local settings adapter used when running without Venus LocalSettings."""

import os
from collections.abc import Callable
from typing import Any

from .telemetry import Row


class SettingsDevice:
    def __init__(
        self,
        *args: Any,
        supportedSettings: Row | None = None,
        eventCallback: Callable[[str, Any, Any], None] | None = None,
        **kwargs: Any,
    ) -> None:
        self._callback = eventCallback
        self._values = {
            key: setting[1] for key, setting in (supportedSettings or {}).items()
        }

        overrides = {
            "modbus_host": os.getenv("DBUS_HUAWEISUN2000_MODBUS_HOST"),
            "modbus_port": os.getenv("DBUS_HUAWEISUN2000_MODBUS_PORT"),
            "modbus_unit": os.getenv("DBUS_HUAWEISUN2000_MODBUS_UNIT"),
            "phase_type_override": os.getenv("DBUS_HUAWEISUN2000_PHASE_TYPE"),
            "update_time_ms": os.getenv("DBUS_HUAWEISUN2000_UPDATE_TIME_MS"),
            "power_correction_factor": os.getenv("DBUS_HUAWEISUN2000_POWER_CORRECTION"),
        }

        for key, value in overrides.items():
            if value is None:
                continue
            if key in ("modbus_port", "modbus_unit", "update_time_ms"):
                try:
                    self._values[key] = int(value)
                except ValueError:
                    continue
            elif key == "power_correction_factor":
                try:
                    self._values[key] = float(value)
                except ValueError:
                    continue
            else:
                self._values[key] = value

    def addSettings(self, settings: Row) -> None:
        for key, spec in settings.items():
            self._values.setdefault(key, spec[1])

    def __getitem__(self, item: str) -> Any:
        return self._values[item]

    def __setitem__(self, item: str, value: Any) -> None:
        old_value = self._values.get(item)
        self._values[item] = value
        if self._callback is not None:
            self._callback(item, old_value, value)
