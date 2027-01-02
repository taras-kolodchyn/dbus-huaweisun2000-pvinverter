"""Bounded, asynchronous reads on the driver's existing GX settings connection."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from typing import TYPE_CHECKING

from .telemetry import Row

if TYPE_CHECKING:
    from dbus.bus import BusConnection

Snapshot = tuple[float, Row]
Requests = dict[str, tuple[str, str]]

PREFIX = "com.victronenergy."
SYSTEM = {
    "Source": "/Ac/ActiveIn/Source",
    "Soc": "/Dc/Battery/Soc",
    "Voltage": "/Dc/Battery/Voltage",
    "BatteryPower": "/Dc/Battery/Power",
    "BmsControl": "/Control/BmsParameters",
    "Hub": "/Hub",
    "DynamicEssActive": "/DynamicEss/Active",
    "DynamicEssError": "/DynamicEss/ErrorCode",
}
SETTINGS = {
    "AcInput1": "/Settings/SystemSetup/AcInput1",
    "AcInput2": "/Settings/SystemSetup/AcInput2",
    "Hub4Mode": "/Settings/CGwacs/Hub4Mode",
    "BatteryLifeState": "/Settings/CGwacs/BatteryLife/State",
    "GridSetpoint": "/Settings/CGwacs/AcPowerSetPoint",
}
BATTERY = {
    "BatteryConnected": "/Connected",
    "ChargeCurrentLimit": "/Info/MaxChargeCurrent",
}
VEBUS = {
    "VebusConnected": "/Connected",
    "Phases": "/Ac/NumberOfPhases",
    "EssAssistant": "/Hub4/AssistantId",
    "ActiveInput": "/Ac/ActiveIn/ActiveInput",
    "VebusChargeCurrentLimit": "/BatteryOperationalLimits/MaxChargeCurrent",
    **{f"L{i}/OutputPower": f"/Ac/Out/L{i}/P" for i in (1, 2, 3)},
    **{f"L{i}/InputPower": f"/Ac/ActiveIn/L{i}/P" for i in (1, 2, 3)},
}
MPPT = {
    "Instance": "/DeviceInstance",
    "Connected": "/Connected",
    "Voltage": "/Dc/0/Voltage",
    "Current": "/Dc/0/Current",
}
FIELDS = (
    *SYSTEM,
    *SETTINGS,
    *BATTERY,
    *VEBUS,
    *(f"Mppt{i}/{key}" for i in (1, 2) for key in MPPT),
)


def _number(value: object) -> float | None:
    # A Venus invalid value is an empty D-Bus array. Never convert that to zero.
    if (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
    ):
        if isinstance(value, int):
            return int(value)
        return float(value)
    return None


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
        self.snapshot: Snapshot | None = None
        self._batch = 0

    def poll(self, on_result: Callable[[], None]) -> None:
        now = self.clock()
        if self.started is not None and now - self.started < 2:
            return
        if self.started is not None:
            self.snapshot = None
        self._batch += 1
        batch = self._batch
        self.started = now

        def finish(data: Row) -> None:
            if 0 <= self.clock() - now <= 2:
                self.snapshot = (now, {k: _number(v) for k, v in data.items()})
            else:
                self.snapshot = None
            self.started = None
            on_result()

        self._request(
            batch,
            {
                "Names": ("org.freedesktop.DBus", "/org/freedesktop/DBus"),
                "battery": (PREFIX + "system", "/ActiveBmsService"),
                "vebus": (PREFIX + "system", "/VebusService"),
            },
            lambda services: self._request(batch, _requests(services), finish),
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

        for key, (service, path) in paths.items():
            interface, method = (
                ("org.freedesktop.DBus", "ListNames")
                if key == "Names"
                else ("com.victronenergy.BusItem", "GetValue")
            )
            try:
                self.bus.call_async(
                    service,
                    path,
                    interface,
                    method,
                    "",
                    (),
                    lambda value, k=key: received(k, value),
                    lambda error, k=key: received(k, None),
                    timeout=0.8,
                )
            except Exception:
                received(key, None)
