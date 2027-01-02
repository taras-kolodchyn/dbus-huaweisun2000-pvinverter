from datetime import UTC, datetime
import inspect
import logging
import pathlib
import sys
import types
from threading import Event
from unittest.mock import Mock
import pytest

from dbus_huaweisun2000_pvinverter import config
from dbus_huaweisun2000_pvinverter.connector_modbus import ModbusDataCollector2000Delux
from dbus_huaweisun2000_pvinverter.sun2000_modbus.inverter import Sun2000
from driver_lab.venus import settings as settings_module

HuaweiSUN2000Settings = settings_module.HuaweiSUN2000Settings


def test_runtime_modbus_defaults_are_shared():
    connector_params = inspect.signature(
        ModbusDataCollector2000Delux.__init__
    ).parameters
    inverter_params = inspect.signature(Sun2000.__init__).parameters
    settings = HuaweiSUN2000Settings()

    assert config.DEFAULT_MODBUS_HOST == "255.255.255.255"
    assert config.DEFAULT_MODBUS_PORT == 502
    assert config.DEFAULT_MODBUS_UNIT == 0
    assert config.DEFAULT_LOGLEVEL == "INFO"
    assert config.LOGGING == logging.INFO
    assert config.UNCONFIGURED_MODBUS_HOSTS == {"", "0.0.0.0", "255.255.255.255"}
    assert config.ADAPTIVE_POLLING_IDLE_POWER_THRESHOLD_W == 50.0
    assert config.ADAPTIVE_POLLING_IDLE_CONFIRM_CYCLES == 3
    assert config.ADAPTIVE_POLLING_IDLE_MIN_UPDATE_TIME_MS == 5000
    assert config.ADAPTIVE_POLLING_IDLE_MAX_UPDATE_TIME_MS == 10000
    assert config.ADAPTIVE_POLLING_OFFLINE_MIN_UPDATE_TIME_MS == 5000
    assert config.ADAPTIVE_POLLING_OFFLINE_MAX_UPDATE_TIME_MS == 30000
    assert config.PV_INPUT_REFRESH_INTERVAL_S == 2.0

    assert settings.get("modbus_host") == config.DEFAULT_MODBUS_HOST
    assert settings.get("modbus_port") == config.DEFAULT_MODBUS_PORT
    assert settings.get("modbus_unit") == config.DEFAULT_MODBUS_UNIT
    assert settings.get("smart_meter") == config.DEFAULT_SMART_METER == 0
    assert settings.get("shadow_mode") == 0
    assert settings.get("power_probe") == config.DEFAULT_POWER_PROBE == 0

    assert connector_params["host"].default == config.DEFAULT_MODBUS_HOST
    assert connector_params["port"].default == config.DEFAULT_MODBUS_PORT
    assert connector_params["modbus_unit"].default == config.DEFAULT_MODBUS_UNIT
    assert (
        connector_params["power_correction_factor"].default
        == config.DEFAULT_POWER_CORRECTION_FACTOR
    )

    assert inverter_params["port"].default == config.DEFAULT_MODBUS_PORT
    assert inverter_params["modbus_unit"].default == config.DEFAULT_MODBUS_UNIT


def test_docker_playground_documents_explicit_simulator_override():
    repo_root = pathlib.Path(__file__).resolve().parents[1]
    compose = (repo_root / "docker-compose.dev.yml").read_text()
    readme = (repo_root / "README.md").read_text()

    assert "MODBUS_SIM_PORT=15020" in compose
    assert "MODBUS_SIM_UNIT=1" in compose
    assert "DBUS_HUAWEISUN2000_MODBUS_PORT=15020" in compose
    assert "DBUS_HUAWEISUN2000_MODBUS_UNIT=1" in compose
    assert "defaults are host `255.255.255.255`, port `502`, and unit `0`." in readme
    assert "The playground pins the simulator to Modbus unit" in readme


def test_indicator_instance_is_allocated_separately_and_on_demand():
    settings = HuaweiSUN2000Settings()
    with pytest.raises(KeyError):
        settings.get("indicator_instance")
    assert settings.get_indicator_instance() == 100
    assert settings.get("indicator_instance") == "switch:100"
    assert settings.get_vrm_instance() == 1


def test_indicator_assignment_echo_does_not_stop_driver_but_reassignment_does():
    settings = HuaweiSUN2000Settings()
    # LocalSettings returns the free instance, then signals that same value.
    settings.settings._values["indicator_instance"] = "switch:101"
    restart = Event()
    settings.request_restart = restart.set
    assert settings.get_indicator_instance() == 101

    settings.set("indicator_instance", "switch:101")
    assert not restart.is_set()

    settings.set("indicator_instance", "switch:102")
    assert restart.is_set()


def test_gui_language_follows_only_existing_gx_setting(monkeypatch):
    settings = HuaweiSUN2000Settings()
    item_import = Mock()
    item = item_import.return_value
    item.get_value.return_value = "uk"
    monkeypatch.setitem(
        sys.modules, "vedbus", types.SimpleNamespace(VeDbusItemImport=item_import)
    )
    on_change = Mock()
    before = settings.settings._values.copy()
    assert settings.watch_gui_language(on_change) == "uk"
    bus, name, path, callback = item_import.call_args.args
    assert bus is settings.dbus_conn
    assert (name, path) == ("com.victronenergy.settings", "/Settings/Gui/Language")
    callback(name, path, {"Value": "en"})
    on_change.assert_called_once_with("en")
    callback(name, path, {"Text": "English"})
    assert on_change.call_count == 1
    on_change.side_effect = RuntimeError("test display failure")
    callback(name, path, {"Value": "uk"})
    item.set_value.assert_not_called()
    assert settings.settings._values == before
    item_import.side_effect = RuntimeError("unavailable")
    assert settings.watch_gui_language(on_change) is None


def test_periods_read_the_gx_time_zone_without_changing_settings(caplog):
    settings = HuaweiSUN2000Settings()
    settings.dbus_conn = Mock()
    item = settings.dbus_conn.get_object.return_value
    item.GetValue.return_value = "Europe/Kyiv"
    assert settings.get_meter_timezone().key == "Europe/Kyiv"
    settings.dbus_conn.get_object.assert_called_once_with(
        "com.victronenergy.settings", "/Settings/System/TimeZone", introspect=False
    )
    item.GetValue.return_value = "Unknown/Location"
    assert settings.get_meter_timezone() is None
    assert "Using OS local time" in caplog.text
    item.SetValue.assert_not_called()


def test_gx_glib_zone_tracks_summer_and_winter_midnight_without_zoneinfo(monkeypatch):
    from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy

    settings = HuaweiSUN2000Settings()
    settings.dbus_conn = Mock()
    settings.dbus_conn.get_object.return_value.GetValue.return_value = "Europe/Kiev"
    monkeypatch.setitem(sys.modules, "zoneinfo", None)
    glib = Mock()
    monkeypatch.setitem(sys.modules, "gi.repository", types.SimpleNamespace(GLib=glib))
    zone = glib.TimeZone.new_identifier.return_value
    zone.get_identifier.return_value = "Europe/Kiev"

    def interval(kind, stamp):
        assert kind == glib.TimeType.UNIVERSAL
        return int(datetime.fromtimestamp(stamp, UTC).month == 6)

    zone.find_interval.side_effect = interval
    zone.get_offset.side_effect = (7200, 10800).__getitem__
    local = settings.get_meter_timezone()
    glib.TimeZone.new_identifier.assert_called_once_with("Europe/Kiev")
    assert str(local) == "Europe/Kiev"
    for midnight in ("2026-06-28T21:00Z", "2026-12-28T22:00Z"):
        energy = MeterEnergy(zone=local)
        stamp = datetime.fromisoformat(midnight).timestamp()
        for delta, imported in [(-1000, 1), (0, 6), (1000, 10)]:
            energy.observe(
                {
                    "State": "online",
                    "LastUpdateTimestamp": stamp + delta,
                    "Energy/Import": imported,
                    "Energy/Export": 1,
                }
            )
        assert energy.reading().balance == 4 and not energy.reading().partial
        assert energy.select(1) and energy.reading().balance == 5
    glib.TimeZone.new_identifier.return_value = None
    assert settings.get_meter_timezone() is None


@pytest.mark.parametrize(
    "assignment", ["grid:100", "switch", "switch:-1", "switch:32768"]
)
def test_reject_invalid_indicator_instance(assignment):
    settings = HuaweiSUN2000Settings()
    settings.settings._values["indicator_instance"] = assignment
    with pytest.raises(ValueError):
        settings.get_indicator_instance()


def test_runtime_mutable_settings_do_not_request_restart():
    settings = HuaweiSUN2000Settings()
    settings.request_restart = Mock()
    settings.set("position", 2)
    settings.set("custom_name", "Huawei Runtime")
    settings.request_restart.assert_not_called()


def test_connection_settings_still_request_restart():
    settings = HuaweiSUN2000Settings()
    settings.request_restart = Mock()
    settings.set("modbus_host", "192.0.2.20")
    settings.set("smart_meter", 1)
    settings.set("shadow_mode", 1)
    settings.set("power_probe", 1)
    assert settings.request_restart.call_count == 4


def test_numeric_and_invalid_log_levels():
    assert config._resolve_log_level("30") == logging.WARNING
    assert config._resolve_log_level("nonsense") == logging.INFO


def test_async_timezone_is_read_only_and_only_first_reply_counts():
    settings = HuaweiSUN2000Settings()
    settings.dbus_conn = Mock()
    pending = settings.request_timezone()
    assert not pending.done()
    args = settings.dbus_conn.call_async.call_args.args
    assert args[:4] == (
        "com.victronenergy.settings",
        "/Settings/System/TimeZone",
        "com.victronenergy.BusItem",
        "GetValue",
    )
    args[-2]("Europe/Kyiv")
    args[-1](TimeoutError("late failure"))
    assert pending.result().key == "Europe/Kyiv"
    settings.dbus_conn.get_object.assert_not_called()
    second = settings.request_timezone()
    settings.dbus_conn.call_async.call_args.args[-1](TimeoutError())
    assert second.result() is None
    settings.dbus_conn.call_async.side_effect = OSError("no bus")
    assert settings.request_timezone().result() is None


def test_standalone_settings_do_not_exit_the_host_process():
    settings = HuaweiSUN2000Settings()
    settings.set("modbus_host", "unit.invalid")
    assert settings.get("modbus_host") == "unit.invalid"


@pytest.mark.parametrize(
    "assignment", ["grid:1", "pvinverter:-1", "pvinverter:32768", None]
)
def test_reject_invalid_pv_instance(assignment):
    settings = HuaweiSUN2000Settings()
    settings.settings._values["vrm_instance"] = assignment
    with pytest.raises(ValueError):
        settings.get_vrm_instance()
