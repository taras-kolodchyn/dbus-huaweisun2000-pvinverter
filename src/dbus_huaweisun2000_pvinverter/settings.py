#!/usr/bin/env python3

from __future__ import annotations

import logging
import os
import sys
from concurrent.futures import Future
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Callable, Self, TYPE_CHECKING

import dbus

from .telemetry import Row
from . import config

sys.path.insert(
    1,
    os.path.join(
        os.path.dirname(__file__),
        "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python",
    ),
)

try:  # pragma: no cover - exercised only on target hardware
    from settingsdevice import SettingsDevice  # noqa: E402
except ModuleNotFoundError:  # pragma: no cover - allows imports on dev systems

    if not TYPE_CHECKING:
        from .settings_fallback import SettingsDevice

Bus = dbus.bus.BusConnection


class SystemBus(dbus.bus.BusConnection):
    def __new__(cls) -> Self:
        return dbus.bus.BusConnection.__new__(cls, dbus.bus.BusConnection.TYPE_SYSTEM)


class SessionBus(dbus.bus.BusConnection):
    def __new__(cls) -> Self:
        return dbus.bus.BusConnection.__new__(cls, dbus.bus.BusConnection.TYPE_SESSION)


class _GLibZone:
    """Use the GX timezone database on Venus images without Python zoneinfo."""

    def __init__(self, name: str) -> None:
        from gi.repository import GLib

        zone = GLib.TimeZone.new_identifier(name)
        if zone is None:
            raise ValueError(f"Unknown time zone {name}")
        self._zone = zone
        self._universal = GLib.TimeType.UNIVERSAL

    def __str__(self) -> str:
        return self._zone.get_identifier()

    def fromtimestamp(self, stamp: int) -> datetime:
        interval = self._zone.find_interval(self._universal, stamp)
        offset = self._zone.get_offset(interval)
        utc = datetime.fromtimestamp(stamp, UTC).replace(tzinfo=None)
        return utc + timedelta(seconds=offset)


Zone = tzinfo | _GLibZone | None


class HuaweiSUN2000Settings(object):
    RUNTIME_MUTABLE_SETTINGS = {"custom_name", "position"}

    def __init__(self) -> None:
        self.request_restart: Callable[[], None] | None = None
        # path, default value, min, max, logging silent or not
        supported_settings = {
            "modbus_host": [
                "/Settings/HuaweiSUN2000/ModbusHost",
                config.DEFAULT_MODBUS_HOST,
                "",
                "",
                0,
            ],
            "modbus_port": [
                "/Settings/HuaweiSUN2000/ModbusPort",
                config.DEFAULT_MODBUS_PORT,
                1,
                65536,
                0,
            ],
            "modbus_unit": [
                "/Settings/HuaweiSUN2000/ModbusUnit",
                config.DEFAULT_MODBUS_UNIT,
                0,
                247,
                0,
            ],
            "phase_type_override": [
                "/Settings/HuaweiSUN2000/PhaseTypeOverride",
                config.DEFAULT_PHASE_TYPE_OVERRIDE,
                "",
                "",
                0,
            ],
            "custom_name": [
                "/Settings/HuaweiSUN2000/CustomName",
                config.DEFAULT_CUSTOM_NAME,
                "",
                "",
                0,
            ],
            "position": [
                "/Settings/HuaweiSUN2000/Position",
                config.DEFAULT_POSITION,
                0,
                2,
                0,
            ],
            "update_time_ms": [
                "/Settings/HuaweiSUN2000/UpdateTimeMS",
                config.DEFAULT_UPDATE_TIME_MS,
                1000,
                100000,
                0,
            ],
            "power_correction_factor": [
                "/Settings/HuaweiSUN2000/PowerCorrectionFactor",
                config.DEFAULT_POWER_CORRECTION_FACTOR,
                0.001,
                100.0,
                0,
            ],
            "smart_meter": [
                "/Settings/HuaweiSUN2000/SmartMeter",
                config.DEFAULT_SMART_METER,
                0,
                config.SMART_METER_INDICATORS,
                0,
            ],
            "power_probe": [
                "/Settings/HuaweiSUN2000/PowerProbe",
                config.DEFAULT_POWER_PROBE,
                0,
                1,
                0,
            ],
            "shadow_mode": [
                "/Settings/HuaweiSUN2000/ShadowMode",
                config.DEFAULT_SHADOW_MODE,
                0,
                1,
                0,
            ],
            # "HuaweiSUN2000" is our unique id for the moment. This needs some more
            # thought if more than one inverter shall be supported.
            # Unfortunately we can't use the serial number, because we need the config
            # in order to get that one, so we have a catch-22.
            "vrm_instance": [
                "/Settings/Devices/HuaweiSUN2000/ClassAndVrmInstance",
                "pvinverter:1",
                "",
                "",
                0,
            ],
        }
        self.dbus_conn = self._dbusconnection()
        self.settings = SettingsDevice(
            bus=self.dbus_conn,
            supportedSettings=supported_settings,
            eventCallback=self._handle_changed_setting,
        )

    def _dbusconnection(self) -> Bus:
        return SessionBus() if "DBUS_SESSION_BUS_ADDRESS" in os.environ else SystemBus()

    def _handle_changed_setting(
        self, setting: str, oldvalue: Any, newvalue: Any
    ) -> None:
        # LocalSettings can signal the value it just returned from AddSettings.
        if oldvalue == newvalue:
            return

        if setting in self.RUNTIME_MUTABLE_SETTINGS:
            logging.info(
                "Runtime setting changed without restart: %s old=%s new=%s",
                setting,
                oldvalue,
                newvalue,
            )
            return

        logging.info("Requesting service restart after changing %s", setting)
        if self.request_restart is not None:
            self.request_restart()

    def get(self, setting: str) -> Any:
        return self.settings[setting]

    def set(self, setting: str, value: Any) -> None:
        self.settings[setting] = value

    def get_vrm_instance(self) -> int:
        return int(self.settings["vrm_instance"].split(":")[1])

    def watch_gui_language(self, on_change: Callable[[str | None], None]) -> str | None:
        """Read the GX language and follow it without registering a new setting."""

        def changed(_service: str, _path: str, changes: Row) -> None:
            # velib exits the process if an import callback raises.
            try:
                if "Value" in changes:
                    on_change(changes["Value"])
            except Exception:
                logging.exception("Could not refresh Huawei labels")

        try:
            from vedbus import VeDbusItemImport

            # Keep a strong reference. The signal tracker holds weak references.
            self._gui_language = VeDbusItemImport(
                self.dbus_conn,
                "com.victronenergy.settings",
                "/Settings/Gui/Language",
                changed,
            )
            language: str | None = self._gui_language.get_value()
            return language
        except Exception as exc:
            logging.warning("Using English Huawei labels: %s", exc)
            return None

    @staticmethod
    def _zone(name: str) -> Zone:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(name)
        except (ImportError, KeyError):
            return _GLibZone(name)

    def request_timezone(self) -> Future[Zone]:
        """Read localsettings without blocking GLib while the service starts."""
        result: Future[Zone] = Future()

        def resolve(value: object) -> None:
            if result.done():
                return
            try:
                if isinstance(value, Exception):
                    raise value
                zone = self._zone(str(value))
            except Exception as error:
                logging.warning(
                    "Using OS local time for Smart Meter periods: %s", error
                )
                zone = None
            result.set_result(zone)

        try:
            self.dbus_conn.call_async(
                "com.victronenergy.settings",
                "/Settings/System/TimeZone",
                "com.victronenergy.BusItem",
                "GetValue",
                "",
                (),
                resolve,
                resolve,
                timeout=2,
            )
        except Exception as exc:
            resolve(exc)
        return result

    def get_meter_timezone(self) -> Zone:
        # Standalone adapters without a running event loop.
        try:
            item = self.dbus_conn.get_object(
                "com.victronenergy.settings",
                "/Settings/System/TimeZone",
                introspect=False,
            )
            return self._zone(
                str(
                    item.GetValue(dbus_interface="com.victronenergy.BusItem", timeout=2)
                )
            )
        except Exception as exc:
            logging.warning("Using OS local time for Smart Meter periods: %s", exc)
            return None

    def get_indicator_instance(self) -> int:
        # LocalSettings assigns the next free switch instance if 100 is taken.
        self.settings.addSettings(
            {
                "indicator_instance": [
                    "/Settings/Devices/HuaweiSUN2000Meter/ClassAndVrmInstance",
                    "switch:100",
                    "",
                    "",
                    0,
                ]
            }
        )
        role, _, number = self.settings["indicator_instance"].partition(":")
        if role != "switch" or not number.isdecimal() or int(number) > 32767:
            raise ValueError("Invalid Smart Meter indicator instance")
        return int(number)
