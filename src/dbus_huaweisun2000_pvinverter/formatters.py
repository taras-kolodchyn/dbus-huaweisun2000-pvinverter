"""D-Bus text callbacks for inverter measurements, independent of GLib."""

from collections.abc import Callable
from typing import Any

Formatter = Callable[[str | None, Any], str | None]


def _units(unit: str, precision: int = 1) -> Formatter:
    def format_value(_path: str | None, value: float | None) -> str | None:
        if value is None:
            return None
        return f"{round(value, precision)} {unit}"

    return format_value


def _frequency(_path: str | None, value: float | None) -> str | None:
    return None if value is None else f"{value:.4f}Hz"


def _number(_path: str | None, value: object) -> str:
    return f"{value:d}" if isinstance(value, int) else str(value)


FORMATTERS: dict[str, Formatter] = {
    "a": _units("A"),
    "hz": _frequency,
    "kwh": _units("kWh", 2),
    "n": _number,
    "v": _units("V"),
    "w": _units("W"),
    "wh": _units("Wh"),
}
