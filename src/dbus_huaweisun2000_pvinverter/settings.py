#!/usr/bin/env python3

import dbus
from datetime import UTC, datetime, timedelta
import logging
import os
import sys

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

    class SettingsDevice:  # type: ignore
        def __init__(self, *args, supportedSettings=None, eventCallback=None, **kwargs):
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
                "power_correction_factor": os.getenv(
                    "DBUS_HUAWEISUN2000_POWER_CORRECTION"
                ),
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

        def addSettings(self, settings):
            for key, spec in settings.items():
                self._values.setdefault(key, spec[1])

        def __getitem__(self, item):
            return self._values[item]

        def __setitem__(self, item, value):
            old_value = self._values.get(item)
            self._values[item] = value
            if self._callback is not None:
                self._callback(item, old_value, value)


class SystemBus(dbus.bus.BusConnection):
    def __new__(cls):
        return dbus.bus.BusConnection.__new__(cls, dbus.bus.BusConnection.TYPE_SYSTEM)


class SessionBus(dbus.bus.BusConnection):
    def __new__(cls):
        return dbus.bus.BusConnection.__new__(cls, dbus.bus.BusConnection.TYPE_SESSION)


class _GLibZone:
    """Use the GX timezone database on Venus images without Python zoneinfo."""

    def __init__(self, name):
        from gi.repository import GLib

        self._zone = GLib.TimeZone.new_identifier(name)
        if self._zone is None:
            raise ValueError(f"Unknown time zone {name}")
        self._universal = GLib.TimeType.UNIVERSAL

    def __str__(self):
        return self._zone.get_identifier()

    def fromtimestamp(self, stamp):
        interval = self._zone.find_interval(self._universal, stamp)
        offset = self._zone.get_offset(interval)
        utc = datetime.fromtimestamp(stamp, UTC).replace(tzinfo=None)
        return utc + timedelta(seconds=offset)


class HuaweiSUN2000Settings(object):
    RUNTIME_MUTABLE_SETTINGS = {"custom_name", "position"}

    def __init__(self):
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

    def _dbusconnection(self):
        return SessionBus() if "DBUS_SESSION_BUS_ADDRESS" in os.environ else SystemBus()

    def _handle_changed_setting(self, setting, oldvalue, newvalue):
        if setting in self.RUNTIME_MUTABLE_SETTINGS:
            logging.info(
                "Runtime setting changed without restart: %s old=%s new=%s",
                setting,
                oldvalue,
                newvalue,
            )
            return

        logging.info(
            f"setting changed, setting: {setting}, old: {oldvalue}, new: {newvalue}"
        )
        logging.info(
            "Exiting due to new setting. The service will get restarted and pick up "
            "the new setting."
        )
        # I consider this to be a bit of a hack, but it works for now. If there are
        # config changes, the service exits and gets restarted and thus picks up the
        # new settings values.
        sys.exit(0)

    def get(self, setting):
        return self.settings[setting]

    def set(self, setting, value):
        self.settings[setting] = value

    def get_vrm_instance(self):
        return int(self.settings["vrm_instance"].split(":")[1])

    def watch_gui_language(self, on_change):
        """Read the GX language and follow it without registering a new setting."""

        def changed(_service, _path, changes):
            # velib exits the process if an import callback raises.
            try:
                if "Value" in changes:
                    on_change(changes["Value"])
            except Exception:
                logging.exception("Could not refresh Smart Meter labels")

        try:
            from vedbus import VeDbusItemImport

            # Keep a strong reference. The signal tracker holds weak references.
            self._gui_language = VeDbusItemImport(
                self.dbus_conn,
                "com.victronenergy.settings",
                "/Settings/Gui/Language",
                changed,
            )
            return self._gui_language.get_value()
        except Exception as exc:
            logging.warning("Using English Smart Meter labels: %s", exc)
            return None

    def get_meter_timezone(self):
        # Read the GX setting without creating or changing a global setting.
        try:
            item = self.dbus_conn.get_object(
                "com.victronenergy.settings",
                "/Settings/System/TimeZone",
                introspect=False,
            )
            name = str(
                item.GetValue(dbus_interface="com.victronenergy.BusItem", timeout=2)
            )
            try:
                from zoneinfo import ZoneInfo

                return ZoneInfo(name)
            except (ImportError, KeyError):
                return _GLibZone(name)
        except Exception as exc:
            logging.warning("Using OS local time for Smart Meter periods: %s", exc)
            return None

    def get_indicator_instance(self):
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
