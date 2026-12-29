import inspect
import logging
import pathlib
import sys
import types
from unittest.mock import Mock
import pytest


class _FakeModbusTcpClient:
    def __init__(self, *args, **kwargs):
        self._open = False

    def connect(self):
        self._open = True
        return True

    def close(self):
        self._open = False

    def is_socket_open(self):
        return self._open

    def read_holding_registers(self, *args, **kwargs):  # pragma: no cover - unused
        raise RuntimeError("Fake client should not be used in unit tests")


if "pymodbus" not in sys.modules:
    pymodbus = types.ModuleType("pymodbus")
    client_module = types.ModuleType("pymodbus.client")
    sync_module = types.ModuleType("pymodbus.client.sync")
    sync_module.ModbusTcpClient = _FakeModbusTcpClient
    exceptions_module = types.ModuleType("pymodbus.exceptions")
    exceptions_module.ModbusIOException = Exception
    exceptions_module.ConnectionException = Exception
    client_module.sync = sync_module
    pymodbus.client = client_module
    pymodbus.exceptions = exceptions_module
    sys.modules["pymodbus"] = pymodbus
    sys.modules["pymodbus.client"] = client_module
    sys.modules["pymodbus.client.sync"] = sync_module
    sys.modules["pymodbus.exceptions"] = exceptions_module


dbus_stub = types.SimpleNamespace()
sys.modules.setdefault("dbus", dbus_stub)


class _BusConnection(types.SimpleNamespace):
    TYPE_SYSTEM = "system"
    TYPE_SESSION = "session"

    def __new__(cls, *args, **kwargs):
        return super().__new__(cls)


dbus_stub.bus = types.SimpleNamespace(BusConnection=_BusConnection)
dbus_stub.mainloop = types.SimpleNamespace()
sys.modules.setdefault("dbus.mainloop", dbus_stub.mainloop)
dbus_stub.mainloop.glib = types.SimpleNamespace(DBusGMainLoop=object)
sys.modules.setdefault("dbus.mainloop.glib", dbus_stub.mainloop.glib)


SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

from dbus_huaweisun2000_pvinverter import config  # noqa: E402
from dbus_huaweisun2000_pvinverter.connector_modbus import (  # noqa: E402
    ModbusDataCollector2000Delux,
)
from dbus_huaweisun2000_pvinverter.settings import HuaweiSUN2000Settings  # noqa: E402
from dbus_huaweisun2000_pvinverter import settings as settings_module  # noqa: E402
from dbus_huaweisun2000_pvinverter.sun2000_modbus.inverter import Sun2000  # noqa: E402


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


@pytest.mark.parametrize(
    "assignment", ["grid:100", "switch", "switch:-1", "switch:32768"]
)
def test_reject_invalid_indicator_instance(assignment):
    settings = HuaweiSUN2000Settings()
    settings.settings._values["indicator_instance"] = assignment
    with pytest.raises(ValueError):
        settings.get_indicator_instance()


def test_runtime_mutable_settings_do_not_request_restart(monkeypatch):
    settings = HuaweiSUN2000Settings()
    exit_calls = []

    monkeypatch.setattr(
        settings_module.sys, "exit", lambda code=0: exit_calls.append(code)
    )

    settings.set("position", 2)
    settings.set("custom_name", "Huawei Runtime")

    assert exit_calls == []


def test_connection_settings_still_request_restart(monkeypatch):
    settings = HuaweiSUN2000Settings()

    def _raise_exit(code=0):
        raise SystemExit(code)

    monkeypatch.setattr(settings_module.sys, "exit", _raise_exit)

    with pytest.raises(SystemExit):
        settings.set("modbus_host", "192.0.2.20")
    with pytest.raises(SystemExit):
        settings.set("smart_meter", 1)
