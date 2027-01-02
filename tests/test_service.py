# tests/test_service.py
# Self‑contained: provides minimal stubs and loads the target module by file path.

import sys
import pathlib
import importlib.util
import types
import logging
from unittest.mock import Mock

import pytest

# ---- Stubs so the module imports without system deps (dbus/GLib/vedbus/etc) ----
# dbus + mainloop
_db = types.SimpleNamespace()
sys.modules["dbus"] = _db
_db.mainloop = types.SimpleNamespace()
sys.modules["dbus.mainloop"] = _db.mainloop
_db.mainloop.glib = types.SimpleNamespace(DBusGMainLoop=object)
sys.modules["dbus.mainloop.glib"] = _db.mainloop.glib

# GLib
_gi = types.SimpleNamespace(repository=types.SimpleNamespace())
sys.modules["gi"] = _gi
sys.modules["gi.repository"] = _gi.repository


class _GLib:
    @staticmethod
    def timeout_add(ms, func):
        return True


_gi.repository.GLib = _GLib
sys.modules["gi.repository.GLib"] = _GLib


# vedbus
class FakeService:
    def __init__(self, servicename, register=False, bus=None):
        self.servicename = servicename
        self.bus = bus
        self.registered = False
        self.paths = {}
        self.meta = {}

    def add_path(
        self,
        path,
        initial=None,
        gettextcallback=None,
        writeable=False,
        onchangecallback=None,
    ):
        self.paths[path] = initial
        self.meta[path] = {
            "writeable": writeable,
            "gettextcallback": gettextcallback,
            "onchangecallback": onchangecallback,
        }

    def register(self):
        self.registered = True

    def __enter__(self):
        return self.paths

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


vedbus = types.SimpleNamespace(VeDbusService=FakeService)
vedbus.__file__ = "vedbus.py"  # some code prints vedbus.__file__
sys.modules["vedbus"] = vedbus


# connector_modbus
class _FakeConnector:
    def __init__(self, *args, **kwargs):
        pass

    def getData(self):
        return {}


connector_modbus = types.SimpleNamespace(ModbusDataCollector2000Delux=_FakeConnector)
sys.modules["dbus_huaweisun2000_pvinverter.connector_modbus"] = connector_modbus


# settings for module import
class _FakeSettingsModule:
    def __init__(self, *args, **kwargs):
        pass

    def get_vrm_instance(self):
        return 123

    def get(self, key):
        return {
            "custom_name": "test_custom_name",
            "position": 1,
            "update_time_ms": 1000,
        }.get(key, None)


settings = types.SimpleNamespace(HuaweiSUN2000Settings=_FakeSettingsModule)
sys.modules["dbus_huaweisun2000_pvinverter.settings"] = settings

# config
config = types.SimpleNamespace(
    LOGGING=10,
    DEFAULT_MODBUS_HOST="255.255.255.255",
    DEFAULT_MODBUS_PORT=502,
    DEFAULT_MODBUS_UNIT=0,
    DEFAULT_PHASE_TYPE_OVERRIDE="",
    DEFAULT_CUSTOM_NAME="Huawei SUN2000",
    DEFAULT_POSITION=0,
    DEFAULT_UPDATE_TIME_MS=1000,
    DEFAULT_POWER_CORRECTION_FACTOR=1.0,
    SMART_METER_INDICATORS=2,
    ADAPTIVE_POLLING_IDLE_POWER_THRESHOLD_W=50.0,
    ADAPTIVE_POLLING_IDLE_CONFIRM_CYCLES=3,
    ADAPTIVE_POLLING_IDLE_INTERVAL_MULTIPLIER=5,
    ADAPTIVE_POLLING_IDLE_MIN_UPDATE_TIME_MS=5000,
    ADAPTIVE_POLLING_IDLE_MAX_UPDATE_TIME_MS=10000,
    ADAPTIVE_POLLING_OFFLINE_MIN_UPDATE_TIME_MS=5000,
    ADAPTIVE_POLLING_OFFLINE_MAX_UPDATE_TIME_MS=30000,
    UNCONFIGURED_MODBUS_HOSTS={"", "0.0.0.0", "255.255.255.255"},
)
sys.modules["dbus_huaweisun2000_pvinverter.config"] = config
# -------------------------------------------------------------------------------

# Dynamically load the target module from the src tree
SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

package_stub = types.ModuleType("dbus_huaweisun2000_pvinverter")
package_stub.__path__ = [str(SRC_DIR / "dbus_huaweisun2000_pvinverter")]
package_stub.__version__ = "0.0"
sys.modules.setdefault("dbus_huaweisun2000_pvinverter", package_stub)
MODULE_PATH = SRC_DIR / "dbus_huaweisun2000_pvinverter" / "main.py"
spec = importlib.util.spec_from_file_location(
    "dbus_huaweisun2000_pvinverter.main", MODULE_PATH
)
m = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = m
spec.loader.exec_module(m)
sys.modules.pop("dbus", None)
sys.modules.pop("dbus.mainloop", None)
sys.modules.pop("dbus.mainloop.glib", None)
sys.modules.pop("gi", None)
sys.modules.pop("gi.repository", None)
sys.modules.pop("gi.repository.GLib", None)
sys.modules.pop("vedbus", None)
sys.modules.pop("dbus_huaweisun2000_pvinverter.connector_modbus", None)
sys.modules.pop("dbus_huaweisun2000_pvinverter.settings", None)
sys.modules.pop("dbus_huaweisun2000_pvinverter.config", None)

# ----------------------- Local fakes for runtime tests -------------------------


class FakeSettingsForService:
    def __init__(self):
        self.values = {
            "custom_name": "test_custom_name",
            "position": 1,
            "update_time_ms": 1000,
        }

    def get_vrm_instance(self):
        return 123

    def get(self, key):
        return self.values.get(key, None)

    def set(self, key, value):
        self.values[key] = value


class FakeConnectorForService:
    def __init__(self):
        self.calls = 0

    def getData(self):
        self.calls += 1
        return {
            "/Ac/Power": 100,
            "/Ac/Current": 5,
        }


class FakeConnectorWithStatus:
    def __init__(self):
        self.calls = 0

    def getData(self):
        self.calls += 1
        return {
            "/Ac/Power": 42,
            "/Ac/Current": 2,
            "status_message": "All good",
        }


class SequencedConnector:
    def __init__(self, samples):
        self.samples = list(samples)
        self.calls = 0

    def getData(self):
        index = min(self.calls, len(self.samples) - 1)
        self.calls += 1
        return dict(self.samples[index])


class SpyTimeout:
    def __init__(self):
        self.called = 0
        self.ms = None
        self.func = None
        self.calls = []

    def add(self, ms, func):
        self.called += 1
        self.ms = ms
        self.func = func
        self.calls.append((ms, func))
        return True


def build_service(
    timeout_impl=None,
    *,
    partnumber="X",
    hardware_version="0",
    model_id=0,
):
    paths = {
        "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
    }
    settings = FakeSettingsForService()
    connector = FakeConnectorForService()
    if timeout_impl is None:

        def _noop(ms, func):
            return True

        timeout_impl = _noop
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths=paths,
        data_connector=connector,
        partnumber=partnumber,
        hardware_version=hardware_version,
        model_id=model_id,
        # new params are keyword-only in the class and safe to pass from tests
        service_factory=FakeService,
        timeout_add=timeout_impl,
    )
    return svc, connector


# ---------------------------------- Tests --------------------------------------


def test_register_called_and_timeout_scheduled():
    spy = SpyTimeout()
    svc, _ = build_service(timeout_impl=spy.add)
    assert isinstance(svc._dbusservice, FakeService)
    assert svc._dbusservice.registered is True
    assert spy.called == 1
    assert spy.ms == 1000
    assert callable(spy.func) and spy.func == svc._update


def test_meter_disabled_needs_no_extra_connection_or_paths():
    svc, connector = build_service()
    # This connector has no Modbus client. Even accessing it would fail.
    svc._update()
    assert connector.calls == 1
    assert not any("SmartMeter" in path for path in svc._dbusservice.paths)
    assert not any(p.startswith("/Diagnostics/Shadow/") for p in svc._dbusservice.paths)


def test_shadow_only_consumes_existing_reads_and_never_advertises_control():
    root = "/Diagnostics/Shadow/"
    settings = FakeSettingsForService()
    settings.set("smart_meter", 1)
    settings.set("shadow_mode", 1)
    payload = bytearray(78)
    payload[1] = payload[51] = payload[77] = 1
    # Balanced net flow, Huawei L1 export and L3 import.
    payload[64:68] = (1000).to_bytes(4, "big")
    payload[72:76] = (-1000).to_bytes(4, "big", signed=True)
    read = Mock(side_effect=[payload, TimeoutError(), payload])
    pv = {
        "/Ac/Power": 12000,
        "/Ac/MaxPower": 30000,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
    }
    connector = SequencedConnector([pv, dict(pv, **{"/Ac/Power": 9000}), pv, pv])
    connector.invSun2000 = types.SimpleNamespace(read_range=read)
    svc = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    paths = svc._dbusservice.paths
    assert paths.get(root + "State") == "waiting"
    panel = "/Diagnostics/PowerControl/"
    assert paths[panel + "ShadowMode"] == 1
    assert paths[panel + "MaxPower"] is None
    assert not any(k.startswith("/Diagnostics/PowerReadiness/") for k in paths)
    clock = Mock(return_value=0)
    svc._smart_meter._clock = clock
    svc._update()
    assert paths[root + "State"] == "active"
    assert paths[panel + "MaxPower"] == 30000
    assert paths[root + "Total/Limit"] == 12000
    assert paths[root + "PerPhase/Limit"] == 9000
    assert paths[root + "PerPhase/Reduction"] == 3000
    assert paths[root + "PerPhase/RampSlowSeconds"] == 20
    assert paths[root + "PerPhase/RampFastSeconds"] == 2
    assert paths[root + "LimitingPhase"] == 1
    assert paths[root + "L1/GridPower"] == -1000
    assert paths["/Diagnostics/SmartMeter/L1/Power"] == 1000
    assert paths["/Role"] == "pvinverter"
    assert "/Ac/PowerLimit" not in paths
    for path, meta in svc._dbusservice.meta.items():
        if path.startswith((root, panel)):
            assert meta["writeable"] is False
            assert meta["onchangecallback"] is None
    svc._update()
    assert paths["/Ac/Power"] == 9000
    assert paths[root + "Generation"] == 12000
    assert paths[root + "PerPhase/Limit"] == 9000
    read.assert_called_once_with(37100, quantity=39, retries=1, retry_delay=0)
    clock.return_value = 5
    svc._update()
    assert paths[root + "State"] == "read-error"
    assert paths[root + "PerPhase/Limit"] is None
    assert paths["/Connected"] == 1
    clock.return_value = 65
    svc._update()
    assert paths[root + "PerPhase/Limit"] == 9000
    connector.getData = Mock(return_value=None)
    svc._update()
    assert paths[root + "State"] == "inverter-offline"
    assert paths[panel + "MaxPower"] is None
    assert paths[root + "PerPhase/Limit"] is None
    assert read.call_count == 3


def test_precise_gx_time_stays_bound_to_the_poll(monkeypatch):
    from dbus_huaweisun2000_pvinverter import shadow_coordinator

    bus = FakeService("test.service")
    reader = types.SimpleNamespace(snapshot=None)
    shadow = m.ShadowCoordinator(bus, reader, lambda: 2, Mock())
    clock = types.SimpleNamespace(
        monotonic=Mock(side_effect=[22, 23, 24, 30]),
        time=Mock(side_effect=[1022, 1024.1]),
    )
    monkeypatch.setattr(shadow_coordinator, "time", clock)
    root = m.victron_shadow.ROOT
    for poll, expected in [
        (21.25, 1021.25),
        (21.25, 1021.25),
        (23.5, 1023.6),
        (23.5, None),
    ]:
        reader.snapshot = (poll, {})
        shadow.refresh()
        assert bus.paths[root + "GxTimestamp"] == pytest.approx(expected)
        stamp = None if expected is None else int(expected)
        assert bus.paths[root + "LastUpdateTimestamp"] == stamp
    assert clock.time.call_count == 2


def test_shadow_never_activates_disabled_meter():
    settings = FakeSettingsForService()
    settings.set("shadow_mode", 1)
    svc = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        FakeConnectorForService(),
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    svc._update()
    assert svc._dbusservice.paths.get("/Diagnostics/Shadow/State") == "meter-disabled"
    assert (
        "meter-disabled" in svc._dbusservice.paths["/Diagnostics/PowerControl/Reasons"]
    )
    assert "/Ac/PowerLimit" not in svc._dbusservice.paths


def test_shadow_failure_leaves_pv_and_meter_polling_intact():
    class FaultyPaths(dict):
        def __setitem__(self, key, value):
            if key == "/Diagnostics/Shadow/Total/Limit" and value is not None:
                raise ValueError("test publication error")
            super().__setitem__(key, value)

    settings = FakeSettingsForService()
    settings.set("smart_meter", 1)
    settings.set("shadow_mode", 1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=Mock())
    svc = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    paths = svc._dbusservice.paths = FaultyPaths(svc._dbusservice.paths)
    svc._smart_meter.poll = Mock(return_value={"State": "online", "Power": 700})
    svc._shadow.model.update = Mock(
        return_value={"State": "active", "Total/Limit": 100}
    )
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "error"
    assert paths["/Diagnostics/Shadow/Total/Limit"] is None
    svc._shadow.model.update.side_effect = ValueError("test calculation error")
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "error"
    connector.power_sample_valid = False
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "invalid-power"
    assert paths["/Connected"] == 1
    assert paths["/Ac/Power"] == 100
    assert paths["/Diagnostics/SmartMeter/Power"] == 700
    assert connector.calls == 3


@pytest.mark.parametrize("shadow_mode", [0, 1])
def test_indicator_service_reuses_samples_and_has_no_writable_paths(
    tmp_path, monkeypatch, shadow_mode
):
    monkeypatch.setattr(m, "STATE_FILE", tmp_path / "meter.json")
    settings = FakeSettingsForService()
    settings.set("smart_meter", 2)
    settings.set("shadow_mode", shadow_mode)
    settings.get_indicator_instance = Mock(return_value=107)
    settings.get_meter_timezone = Mock(return_value=None)
    settings.watch_gui_language = Mock(return_value="en")
    settings.dbus_conn = object()
    services = {}

    def create_service(name, **kwargs):
        assert kwargs["register"] is False
        services[name] = FakeService(name, **kwargs)
        return services[name]

    payload = bytearray(78)
    payload[1] = payload[51] = payload[77] = 1
    payload[26:30] = (-350).to_bytes(4, "big", signed=True)
    payload[64:68] = (-350).to_bytes(4, "big", signed=True)
    newer = payload.copy()
    newer[26:30] = newer[64:68] = (10).to_bytes(4, "big")
    read = Mock(side_effect=[payload, newer, TimeoutError(), payload])
    connector = SequencedConnector(
        [
            {
                "/Ac/Power": 42,
                "/Ac/MaxPower": 30000,
                "/Ac/NumberOfPhases": 3,
                "/Diagnostics/DeviceStatus": 513,
            }
        ]
    )
    connector.invSun2000 = types.SimpleNamespace(read_range=read)
    pv_name = "com.victronenergy.pvinverter.sun2000"
    ui_name = "com.victronenergy.switch.huawei_smart_meter"
    svc = m.DbusSun2000Service(
        pv_name,
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=create_service,
        timeout_add=SpyTimeout().add,
    )
    assert set(services) == {pv_name, ui_name}
    ui = services[ui_name]
    assert ui.registered and ui.bus is settings.dbus_conn
    assert ui.bus is not services[pv_name].bus
    assert ui.paths["/DeviceInstance"] == 107
    assert services[pv_name].paths["/DeviceInstance"] == 123
    assert ui.paths["/ProductId"] == 0xC069
    assert ui.paths["/CustomName"] == "Huawei Smart Meter"
    for path, meta in ui.meta.items():
        assert not path.startswith(
            ("/Ac", "/Dc", "/Role", "/Settings", "/SwitchableOutput")
        )
        assert not meta["writeable"] and meta["onchangecallback"] is None
    assert not any(key.startswith("/GenericInput") for key in services[pv_name].paths)
    state = "/GenericInput/0/"
    total = "/GenericInput/1/"
    labels = ui.paths[state + "Settings/Labels"]
    assert labels[ui.paths[state + "Value"]] == "Waiting"
    assert ui.paths[total + "Value"] is None
    clock = Mock(return_value=0)
    svc._smart_meter._clock = clock
    svc._update()
    svc._update()
    read.assert_called_once_with(37100, quantity=39, retries=1, retry_delay=0)
    assert labels[ui.paths[state + "Value"]] == "Online"
    assert ui.paths[total + "Value"] == 350
    assert services[pv_name].paths["/Diagnostics/SmartMeter/Power"] == -350
    assert services[pv_name].paths["/Ac/Power"] == 42
    (language_changed,) = settings.watch_gui_language.call_args.args
    language_changed("uk")
    settings.watch_gui_language.assert_called_once()
    panel = "/Diagnostics/PowerControl/"
    if shadow_mode:
        assert services[pv_name].paths[panel + "Language"] == "uk"
        assert "запис" in services[pv_name].paths[panel + "Blockers"].lower()
    else:
        assert not any(k.startswith(panel) for k in services[pv_name].paths)
    assert ui.paths["/GenericInput/5/Settings/PrimaryLabel"] == "Сьогодні"
    assert ui.paths[total + "Settings/PrimaryLabel"] == "Імпорт"
    assert ui.paths[total + "Value"] == 350
    language_changed("en")
    if shadow_mode:
        assert services[pv_name].paths[panel + "Language"] == "en"
    assert ui.paths["/GenericInput/5/Settings/PrimaryLabel"] == "Today"
    assert connector.calls == 2 and read.call_count == 1
    clock.return_value = 5
    svc._update()
    assert ui.paths[total + "Value"] == -10
    pv_paths = services[pv_name].paths
    if shadow_mode:
        assert pv_paths["/Diagnostics/Shadow/State"] == "active"
        assert pv_paths["/Diagnostics/Shadow/GridPower"] == -10
        assert pv_paths["/Diagnostics/Shadow/Total/Limit"] == 32
        assert pv_paths["/Diagnostics/Shadow/PerPhase/Limit"] == 12
    else:
        assert not any(p.startswith("/Diagnostics/Shadow/") for p in pv_paths)
    assert ui.paths["/GenericInput/5/Status"] == 0
    assert ui.paths["/GenericInput/5/Value"] == 0
    assert read.call_count == 2
    clock.return_value = 10
    svc._update()
    assert labels[ui.paths[state + "Value"]] == "Read error"
    assert ui.paths[total + "Value"] is None
    assert ui.paths[total + "Status"] == 1
    assert ui.paths["/GenericInput/8/Value"] is None
    assert ui.paths["/GenericInput/9/Settings/ShowUIInput"] == 0
    assert services[pv_name].paths["/Connected"] == 1
    clock.return_value = 70
    svc._update()
    assert ui.paths[total + "Value"] == 350
    assert ui.paths[total + "Status"] == 0
    connector.getData = Mock(return_value=None)
    svc._update()
    assert labels[ui.paths[state + "Value"]] == "Inverter offline"
    assert ui.paths[total + "Value"] is None
    assert read.call_count == 4


def test_indicator_registration_failure_keeps_pv_and_meter_diagnostics(caplog):
    settings = FakeSettingsForService()
    settings.set("smart_meter", 2)
    settings.get_indicator_instance = Mock(side_effect=RuntimeError("Unavailable"))
    connector = FakeConnectorWithStatus()
    payload = bytearray(78)
    payload[1] = payload[51] = payload[77] = 1
    connector.invSun2000 = types.SimpleNamespace(read_range=Mock(return_value=payload))
    svc = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    assert "Smart Meter indicators unavailable" in caplog.text
    svc._update()
    paths = svc._dbusservice.paths
    assert paths["/Connected"] == 1
    assert paths["/Ac/Power"] == 42
    assert paths["/Diagnostics/SmartMeter/State"] == "online"
    assert paths["/Diagnostics/SmartMeter/Power"] == 0


def test_meter_is_read_only_isolated_and_invalidated_on_disconnect():
    root = "/Diagnostics/SmartMeter/"
    payload = bytearray(78)
    payload[1] = payload[51] = payload[77] = 1
    payload[26:30] = (-350).to_bytes(4, "big", signed=True)
    read = Mock(side_effect=[payload, TimeoutError(), payload])
    connector = FakeConnectorWithStatus()
    connector.invSun2000 = types.SimpleNamespace(read_range=read)
    settings = FakeSettingsForService()
    settings.set("smart_meter", 1)
    settings.get_indicator_instance = Mock()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=spy.add,
    )
    paths = svc._dbusservice.paths
    settings.get_indicator_instance.assert_not_called()
    settings.set = Mock()
    baseline = m.DbusSun2000Service(
        "test.service",
        FakeSettingsForService(),
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=spy.add,
    )
    added = paths.keys() - baseline._dbusservice.paths.keys()
    assert len(added) == 24
    for path in added:
        assert path.startswith(root)
        assert svc._dbusservice.meta[path]["writeable"] is False
        assert svc._dbusservice.meta[path]["onchangecallback"] is None
    assert paths[root + "State"] == "waiting"
    assert paths[root + "Power"] is None
    format_meter = svc._dbusservice.meta[root + "Power"]["gettextcallback"]
    assert format_meter(root + "Power", None) == "---"
    assert format_meter(root + "Power", -350) == "-350 W"
    assert format_meter(root + "Energy/Reactive", 1.23) == "1.23 kvarh"
    assert format_meter(root + "Type", 1) == "three-phase"
    assert format_meter(root + "State", "offline") == "offline"
    clock = Mock(return_value=0)
    svc._smart_meter._clock = clock
    svc._update()
    assert paths[root + "Power"] == -350
    assert paths["/Ac/Power"] == 42
    assert paths["/Role"] == "pvinverter"
    svc._update()
    assert paths[root + "Power"] == -350
    assert read.call_count == 1

    clock.return_value = 5
    svc._update()
    assert paths[root + "State"] == "read-error"
    assert paths[root + "Power"] is None
    assert paths["/Ac/Power"] == 42
    assert paths["/Status"] == "All good"
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/FailureCount"] == 0
    assert paths["/Diagnostics/SuccessCount"] == 3
    # Three samples at 42 W still put the inverter into idle polling,
    # independently of the much higher absolute meter power.
    assert paths["/Diagnostics/PollingMode"] == "idle"
    assert spy.ms == 5000

    clock.return_value = 65
    svc._update()
    assert paths[root + "Power"] == -350
    connector.getData = Mock(return_value=None)
    svc._update()
    assert paths["/Connected"] == 0
    assert paths[root + "State"] == "inverter-offline"
    assert all(paths[path] is None for path in added - {root + "State"})
    assert read.call_count == 3
    settings.set.assert_not_called()


def test_mgmt_and_info_paths_exist():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    assert "/Mgmt/ProcessName" in p
    assert "/Mgmt/ProcessVersion" in p
    assert "/Mgmt/Connection" in p
    assert "/DeviceInstance" in p
    assert "/ProductName" in p
    assert "/CustomName" in p
    assert "/FirmwareVersion" in p
    assert "/Info/SoftwareVersion" in p
    assert "/HardwareVersion" in p
    assert "/Info/PhaseType" in p


def test_build_dbus_paths_uses_shared_metric_schema():
    paths = m._build_dbus_paths()
    assert paths["/Ac/Power"]["initial"] == 0
    assert callable(paths["/Ac/Power"]["textformat"])
    assert paths["/Ac/MaxPower"]["initial"] == 20000
    assert paths["/Status"]["initial"] == ""
    assert "textformat" not in paths["/Status"]


def test_basic_required_paths_and_defaults():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    assert p["/Role"] == "pvinverter"
    assert "/Ac/PowerLimit" not in p  # Only the isolated simulator handles limits.
    assert p["/StatusCode"] is None
    assert p["/Connected"] == 1
    assert p["/ProductId"] == 0
    assert p["/Position"] == 1
    assert p["/UpdateIndex"] == 0


def test_status_is_invalid_until_a_sample_and_cleared_on_disconnect():
    class Connector:
        def getData(self):
            return self.sample

    connector = Connector()
    service = m.DbusSun2000Service(
        servicename="test.service",
        settings=FakeSettingsForService(),
        paths=m._build_dbus_paths(),
        data_connector=connector,
        service_factory=FakeService,
        timeout_add=lambda ms, func: True,
    )
    dbus = service._dbusservice
    paths = dbus.paths
    status_paths = ("/StatusCode", "/Ac/StatusCode", "/Diagnostics/DeviceStatus")
    for path in status_paths:
        assert paths[path] is None
        assert dbus.meta[path]["writeable"] is False
    connector.sample = {
        "/StatusCode": 7,
        "/Diagnostics/DeviceStatus": 513,
        "status_message": "Grid connection: power limited",
    }
    service._update()
    assert paths["/StatusCode"] == paths["/Ac/StatusCode"] == 7
    assert paths["/Diagnostics/DeviceStatus"] == 513
    assert paths["/Status"] == "Grid connection: power limited"
    connector.sample = None
    service._update()
    assert paths["/Connected"] == 0
    assert paths["/Status"].startswith("Update failed")
    assert all(paths[path] is None for path in status_paths)
    connector.sample = {
        "/StatusCode": 8,
        "/Diagnostics/DeviceStatus": 0xA000,
        "status_message": "Standby: no irradiation",
    }
    service._update()
    assert paths["/Connected"] == 1
    assert paths["/StatusCode"] == paths["/Ac/StatusCode"] == 8
    assert paths["/Status"] == "Standby: no irradiation"


def test_diagnostics_paths_exist_with_initial_defaults():
    svc, _ = build_service()
    p = svc._dbusservice.paths

    assert p["/Diagnostics/PollingMode"] == "active"
    assert p["/Diagnostics/SuccessCount"] == 0
    assert p["/Diagnostics/FailureCount"] == 0
    assert p["/Diagnostics/ConsecutiveFailures"] == 0
    assert p["/Diagnostics/LatencyAverage"] is None
    assert p["/Diagnostics/LastUpdateTimestamp"] is None


def test_product_id_uses_model_id_when_available():
    svc, _ = build_service(model_id=444.0)
    p = svc._dbusservice.paths

    assert p["/ProductId"] == 444
    assert p["/ModelID"] == 444.0


def test_hardware_version_falls_back_to_part_number_for_unknown_values():
    svc, _ = build_service(
        partnumber="01075485-002",
        hardware_version="unknown",
    )
    p = svc._dbusservice.paths

    assert p["/HardwareVersion"] == "01075485-002"


def test_runtime_noise_filter_drops_noisy_root_messages():
    filt = m._RuntimeNoiseFilter()
    dropped = logging.LogRecord(
        name="root",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="set /Ac/Power to 100",
        args=(),
        exc_info=None,
    )
    kept = logging.LogRecord(
        name="root",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Starting up",
        args=(),
        exc_info=None,
    )

    assert filt.filter(dropped) is False
    assert filt.filter(kept) is True


def test_position_comes_from_settings():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    assert p["/Position"] == 1  # from FakeSettingsForService


def test_update_writes_and_increments_index():
    svc, conn = build_service()
    p = svc._dbusservice.paths
    old = p["/UpdateIndex"]
    svc._update()
    assert p["/Ac/Power"] == 100
    assert p["/Ac/Current"] == 5
    assert p["/UpdateIndex"] == (old + 1) % 256
    assert conn.calls >= 1


def test_update_success_populates_diagnostics():
    svc, _ = build_service()
    p = svc._dbusservice.paths

    assert svc._update() is False

    assert p["/Diagnostics/PollingMode"] == "active"
    assert p["/Diagnostics/SuccessCount"] == 1
    assert p["/Diagnostics/FailureCount"] == 0
    assert p["/Diagnostics/ConsecutiveFailures"] == 0
    assert isinstance(p["/Diagnostics/LatencyAverage"], (int, float))
    assert isinstance(p["/Diagnostics/LastUpdateTimestamp"], float)
    assert p["/Diagnostics/LatencyAverage"] == p["/Latency"]


def test_multiple_updates_wrap_beyond_255():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    for _ in range(254):
        svc._update()
    svc._update()  # -> 255
    assert p["/UpdateIndex"] == 255
    svc._update()  # -> 0
    assert p["/UpdateIndex"] == 0
    svc._update()  # -> 1
    assert p["/UpdateIndex"] == 1


def test_update_does_not_increment_on_exception():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeService,
        timeout_add=spy.add,
    )
    p = svc._dbusservice.paths
    before = p["/UpdateIndex"]
    assert svc._update() is False
    assert p["/UpdateIndex"] == before


def test_writeable_flags_and_callbacks_present():
    svc, _ = build_service()
    meta = svc._dbusservice.meta
    assert meta["/Connected"]["writeable"] is True
    assert meta["/Position"]["writeable"] is True
    assert meta["/CustomName"]["writeable"] is True
    assert callable(meta["/Ac/Power"]["gettextcallback"])
    assert callable(meta["/Ac/Power"]["onchangecallback"])


def test_handlechangedvalue_accepts_changes():
    svc, _ = build_service()
    assert svc._handlechangedvalue("/any", 42) is True


def test_handlechangedvalue_updates_position_setting():
    svc, _ = build_service()

    assert svc._handlechangedvalue("/Position", 2) is True
    assert svc._settings.get("position") == 2


def test_handlechangedvalue_rejects_invalid_position():
    svc, _ = build_service()

    assert svc._handlechangedvalue("/Position", 99) is False
    assert svc._settings.get("position") == 1

    assert svc._handlechangedvalue("/Position", "bad") is False
    assert svc._settings.get("position") == 1


def test_handlechangedvalue_updates_custom_name_setting():
    svc, _ = build_service()

    assert svc._handlechangedvalue("/CustomName", "Huawei Field") is True
    assert svc._settings.get("custom_name") == "Huawei Field"


def test_unconfigured_host_detection():
    assert m._is_unconfigured_host("255.255.255.255") is True
    assert m._is_unconfigured_host("0.0.0.0") is True
    assert m._is_unconfigured_host("") is True
    assert m._is_unconfigured_host("192.168.1.20") is False


def test_update_with_status_message_sets_status_and_latency():
    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Status": {"initial": ""},
        },
        data_connector=FakeConnectorWithStatus(),
        service_factory=FakeService,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    assert p["/Status"] == ""
    svc._update()
    assert p["/Status"] == "All good"
    assert p["/Connected"] == 1
    assert isinstance(p["/Latency"], (int, float))


def test_update_success_avoids_info_log_spam(caplog):
    svc, _ = build_service()

    with caplog.at_level(logging.INFO, logger=m.LOG.name):
        assert svc._update() is False

    assert not [record for record in caplog.records if record.levelno == logging.INFO]


def test_update_handles_none_data_and_disarms_connection():
    class NoneConnector:
        def getData(self):
            return None

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=NoneConnector(),
        service_factory=FakeService,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    before = p["/UpdateIndex"]
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert svc._update() is False
    assert p["/UpdateIndex"] == before
    assert p["/Connected"] == 0
    assert p["/Status"].startswith("Update failed")
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 1
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"


def test_update_failure_logs_warning_with_backoff(caplog):
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeService,
        timeout_add=lambda ms, func: True,
    )

    with caplog.at_level(logging.WARNING, logger=m.LOG.name):
        assert svc._update() is False

    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert any("Update failed for test.service" in message for message in warnings)
    assert any("retry in" in message for message in warnings)


def test_update_reschedules_after_completion():
    spy = SpyTimeout()
    svc, _ = build_service(timeout_impl=spy.add)

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert len(spy.calls) == 2


def test_update_failure_reschedules_with_exponential_backoff():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeService,
        timeout_add=spy.add,
    )

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"
    assert svc._update() is False
    assert spy.calls[-1] == (10000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"


def test_update_failure_populates_diagnostics():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeService,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    assert svc._update() is False

    assert p["/Diagnostics/PollingMode"] == "offline"
    assert p["/Diagnostics/SuccessCount"] == 0
    assert p["/Diagnostics/FailureCount"] == 1
    assert p["/Diagnostics/ConsecutiveFailures"] == 1
    assert p["/Diagnostics/LatencyAverage"] is None
    assert p["/Diagnostics/LastUpdateTimestamp"] is None


def test_update_success_recovers_from_offline_polling():
    class FlakyConnector:
        def __init__(self):
            self.calls = 0

        def getData(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return {"/Ac/Power": 200, "/Ac/Current": 1}

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
        },
        data_connector=FlakyConnector(),
        service_factory=FakeService,
        timeout_add=spy.add,
    )

    assert svc._update() is False
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"
    assert spy.calls[-1] == (5000, svc._update)

    assert svc._update() is False
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "active"
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert spy.calls[-1] == (1000, svc._update)


def test_update_diagnostics_tracks_rolling_latency_average(monkeypatch):
    svc, connector = build_service()
    p = svc._dbusservice.paths
    ticks = iter((1, 1.1, 2, 2.2, 3, 3.3, 4))
    from dbus_huaweisun2000_pvinverter import poll_cycle, publication

    clock = types.SimpleNamespace(monotonic=lambda: next(ticks), time=lambda: 123.0)
    monkeypatch.setattr(poll_cycle, "time", clock)
    monkeypatch.setattr(publication, "time", clock)
    for _ in range(3):
        svc._update()
    connector.getData = lambda: None
    svc._update()

    assert p["/Diagnostics/PollingMode"] == "offline"
    assert p["/Diagnostics/SuccessCount"] == 3
    assert p["/Diagnostics/FailureCount"] == 1
    assert p["/Diagnostics/ConsecutiveFailures"] == 1
    assert p["/Diagnostics/LatencyAverage"] == 200.0
    assert p["/Diagnostics/LastUpdateTimestamp"] == 123.0


def test_update_enters_idle_polling_after_consecutive_low_power_samples():
    settings = FakeSettingsForService()
    spy = SpyTimeout()
    connector = SequencedConnector(
        [
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
        ]
    )
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Dc/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Yield/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=connector,
        service_factory=FakeService,
        timeout_add=spy.add,
    )

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._update() is False
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "idle"


def test_update_returns_to_active_polling_after_power_recovers():
    settings = FakeSettingsForService()
    spy = SpyTimeout()
    connector = SequencedConnector(
        [
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {
                "/Ac/Power": 200,
                "/Ac/Current": 1,
                "/Dc/Power": 250,
                "/Yield/Power": 250,
            },
        ]
    )
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Dc/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Yield/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=connector,
        service_factory=FakeService,
        timeout_add=spy.add,
    )

    svc._update()
    svc._update()
    svc._update()
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "idle"

    svc._update()
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "active"
    svc._update()
    assert spy.calls[-1] == (1000, svc._update)


@pytest.mark.parametrize("meter", [0, 1])
def test_optional_power_probe_runs_after_existing_reads(meter):
    settings = FakeSettingsForService()
    settings.set("power_probe", 1)
    settings.set("smart_meter", meter)
    root = "/Diagnostics/PowerReadiness/"
    pv = {
        "/Ac/Power": 1250,
        "/Ac/MaxPower": 30000,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
    }
    connector = SequencedConnector([pv, pv])
    calls = []

    def read(address, quantity, retries, retry_delay):
        calls.append(address)
        if address == 37100:
            return bytes(78)
        assert (address, quantity, retries, retry_delay) == (40125, 1, 1, 0)
        return b"\x03\xe8"

    connector.invSun2000 = types.SimpleNamespace(read_range=read)
    svc = m.DbusSun2000Service(
        "test.probe",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    svc._update()
    svc._update()
    assert calls == ([37100, 40125] if meter else [40125])
    paths = svc._dbusservice.paths
    assert paths[root + "R40125/Value"] == 100 and paths["/Connected"] == 1
    assert paths["/Diagnostics/PowerControl/ShadowMode"] == 0
    assert "probe-incomplete" in paths["/Diagnostics/PowerControl/Reasons"]
    assert "/Ac/PowerLimit" not in paths
    assert all(
        not meta["writeable"]
        for key, meta in svc._dbusservice.meta.items()
        if key.startswith(root)
    )
    connector.getData = Mock(return_value=None)
    svc._update()
    assert paths[root + "State"] == "unavailable"
    assert paths[root + "R40125/Value"] is None


def test_failed_panel_publish_recovers_without_interrupting_polling():
    class FailingPaths(dict):
        fail = True

        def __setitem__(self, key, value):
            if self.fail and key == "/Diagnostics/PowerControl/Reasons":
                self.fail = False
                raise RuntimeError("panel update failed")
            super().__setitem__(key, value)

    settings = FakeSettingsForService()
    settings.set("shadow_mode", 1)
    pv = {"/Ac/MaxPower": 30000, "/Ac/Power": 1100}
    connector = SequencedConnector([pv, None, pv])
    svc = m.DbusSun2000Service(
        "test.panel",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=SpyTimeout().add,
    )
    paths = svc._dbusservice.paths = FailingPaths(svc._dbusservice.paths)
    svc._update()
    assert paths["/Ac/Power"] == 1100 and paths["/Connected"] == 1
    svc._update()
    root = "/Diagnostics/PowerControl/"
    assert paths[root + "MaxPower"] is None
    svc._update()
    assert paths[root + "MaxPower"] == 30000 and paths["/Connected"] == 1
    assert paths[root + "PowerControl"] == 0
    assert "/Ac/PowerLimit" not in paths


def test_interrupted_pv_batch_retries_once_and_does_not_report_success():
    class InterruptedService(FakeService):
        broken = True

        def __exit__(self, *args):
            if self.broken:
                raise RuntimeError("D-Bus flush failed")

    timer = SpyTimeout()
    connector = FakeConnectorForService()
    service = m.DbusSun2000Service(
        "test.pv",
        FakeSettingsForService(),
        m._build_dbus_paths(),
        connector,
        service_factory=InterruptedService,
        timeout_add=timer.add,
    )
    assert timer.func() is False
    assert timer.called == 2
    assert timer.ms == 5000
    assert service._dbusservice.paths["/UpdateIndex"] == 0
    service._dbusservice.broken = False
    assert timer.func() is False
    assert timer.called == 3
    assert timer.ms == 1000
    paths = service._dbusservice.paths
    assert paths["/UpdateIndex"] == 1
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/SuccessCount"] == 1
    assert paths["/Diagnostics/FailureCount"] == 1
    assert paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert paths["/Ac/Power"] == 100


@pytest.mark.parametrize("value", [1.5, -0.5, True, float("inf")])
def test_position_change_rejects_non_integral_or_boolean_topology(value):
    service, _ = build_service()
    assert service._handlechangedvalue("/Position", value) is False
    assert service._settings.get("position") == 1


@pytest.mark.parametrize(
    "oneshot,delay", [("50", 100), ("invalid", 2000), (None, None)]
)
def test_startup_waits_for_host_and_complete_identity(monkeypatch, oneshot, delay):
    settings = FakeSettingsForService()
    settings.values.update(modbus_host="0.0.0.0", modbus_port=502, modbus_unit=1)
    timer = []
    stopped = []
    reads = []
    services = []

    class Loop:
        def run(self):
            if settings.get("modbus_host") == "0.0.0.0":
                settings.set("modbus_host", "test.invalid")
                return
            if services and oneshot is None:
                assert len(timer) == 1  # No stop timer in continuous operation.
                return
            _, callback, args = timer[-1]
            assert not callback(*args)

        def quit(self):
            stopped.append(timer[-1][0])

    class Collector:
        def __init__(self, host, port, modbus_unit, power_correction_factor):
            self.host = host

        def getStaticData(self, **kwargs):
            reads.append(self.host)
            if len(reads) == 1:
                return None
            return dict(
                Model="M3",
                ModelID=42,
                SN="fake",
                PN="pn",
                FirmwareVersion="1",
                SoftwareVersion="2",
                HardwareVersion="3",
                PhaseType="Three-phase",
            )

        def set_phase_type(self, value):
            self.topology = value

    if oneshot is None:
        monkeypatch.delenv("DBUS_HUAWEISUN2000_ONESHOT", raising=False)
    else:
        monkeypatch.setenv("DBUS_HUAWEISUN2000_ONESHOT", oneshot)
    monkeypatch.setattr(m, "HuaweiSUN2000Settings", lambda: settings)
    monkeypatch.setattr(m, "ModbusDataCollector2000Delux", Collector)
    monkeypatch.setattr(m, "DbusSun2000Service", lambda **kw: services.append(kw))
    monkeypatch.setattr(m, "DBusGMainLoop", lambda **kw: None)
    monkeypatch.setattr(
        m,
        "GLib",
        types.SimpleNamespace(
            MainLoop=Loop,
            timeout_add=lambda ms, cb, *args: timer.append((ms, cb, args)),
        ),
    )
    monkeypatch.setattr(m.logging, "basicConfig", lambda **kw: None)
    for name in ("pymodbus", "dbus"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)
    m.main()
    assert stopped == ([10000] if delay is None else [10000, delay])
    assert reads == ["test.invalid", "test.invalid"]
    (service,) = services
    assert service["serialnumber"] == "fake"
    assert service["model_id"] == 42
    assert service["data_connector"].topology == "Three-phase"
    assert "/Ac/PowerLimit" not in service["paths"]
    with pytest.raises(RuntimeError):
        service["read_executor"].submit(lambda: None)


def test_worker_delivers_meter_failure_on_main_loop_then_resumes(monkeypatch):
    from concurrent.futures import Future

    queue = []
    worker = []

    def submit(operation):
        future = Future()
        worker.append((future, operation))
        return future

    def run_worker():
        future, action = worker.pop(0)
        try:
            future.set_result(action())
        except Exception as exc:
            future.set_exception(exc)

    monkeypatch.setattr(
        m.GLib, "idle_add", lambda cb, arg: queue.append((cb, arg)), raising=False
    )
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, shadow_mode=1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=lambda *a: None)
    settings.dbus_conn = types.SimpleNamespace(call_async=lambda: None)

    class Reader:
        snapshot = (1, {})

        def __init__(self, bus):
            pass

        def poll(self, callback):
            raise RuntimeError("GX offline")

    monkeypatch.setattr(m, "VictronReader", Reader)
    service = m.DbusSun2000Service(
        "test.worker",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    assert service._gx_reader.snapshot is None
    assert [ms for ms, _ in timer.calls] == [2000, 1000, 1000]
    service._smart_meter.poll = Mock(side_effect=TimeoutError("meter offline"))
    paths = service._dbusservice.paths
    service._update()
    run_worker()
    assert paths["/UpdateIndex"] == 0
    cb, arg = queue.pop()
    cb(arg)
    assert paths["/UpdateIndex"] == 1
    assert timer.called == 3
    run_worker()
    cb, arg = queue.pop()
    cb(arg)
    assert paths["/Diagnostics/Shadow/State"] == "read-error"
    assert paths["/Connected"] == 1
    assert timer.called == 4
    assert 100 <= timer.ms <= 1000
    assert not worker and not queue


def test_idle_requires_three_fresh_samples_strictly_below_threshold():
    timer = SpyTimeout()
    service, connector = build_service(timer.add)
    for watts, interval in [
        (0, 1000),
        (20, 1000),
        (-50, 1000),
        (1, 1000),
        (0, 1000),
        (49, 5000),
        (50, 1000),
    ]:
        connector.getData = lambda: {"/Ac/Power": watts}
        service._update()
        assert timer.ms == interval


def test_startup_handles_invalid_product_identity_and_missing_hardware():
    service, _ = build_service(model_id="?", hardware_version=None, partnumber="PN")
    assert service._dbusservice.paths["/ProductId"] == 0
    assert service._dbusservice.paths["/HardwareVersion"] == "PN"


def test_first_ac_input_is_a_valid_position():
    service, _ = build_service()
    assert service._handlechangedvalue("/Position", 0)
    assert service._settings.get("position") == 0


def test_shadow_error_and_lost_gx_do_not_block_the_next_cycle():
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, shadow_mode=1, power_probe=1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=Mock())
    svc = m.DbusSun2000Service(
        "test.shadow",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=timer.add,
    )
    svc._smart_meter.poll = Mock(return_value={"State": "online", "Power": 150})
    svc._probe.poll = Mock(side_effect=TimeoutError("busy"))
    svc._shadow.victron.observe = Mock(side_effect=ValueError("invalid pair"))
    svc._shadow._publish_shadow = Mock(side_effect=RuntimeError("busy bus"))
    svc._indicators = types.SimpleNamespace(
        publish=Mock(side_effect=RuntimeError("busy"))
    )
    svc._update()
    paths = svc._dbusservice.paths
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/SmartMeter/Power"] == 150
    assert paths["/Diagnostics/PowerControl/PowerControl"] == 0
    assert timer.called == 2
    svc._shadow.victron.evaluate = Mock(side_effect=ValueError("missing values"))
    svc._shadow.refresh()
    assert paths[m.victron_shadow.ROOT + "State"] == "error"
    assert paths[m.victron_shadow.ROOT + "Limit"] is None
    svc._update()
    assert paths["/Diagnostics/SuccessCount"] == 2
    assert timer.called == 3
    assert "/Ac/PowerLimit" not in paths


def test_malformed_power_does_not_confirm_idle_or_slow_retry():
    timer = SpyTimeout()
    service, connector = build_service(timeout_impl=timer.add)
    connector.getData = lambda: {"/Ac/Power": "invalid"}
    for _ in range(4):
        service._update()
        assert timer.ms == 1000
        assert service._dbusservice.paths["/Diagnostics/PollingMode"] == "active"


def test_failed_victron_publication_invalidates_panel_limit_before_recovery():
    class InterruptedService(FakeService):
        broken = True

        def __exit__(self, *args):
            if self.broken:
                raise RuntimeError("flush failed")

    svc, _ = build_service()
    assert svc._poll_victron() is False
    bus = InterruptedService("test.shadow")
    panel = []
    shadow = m.ShadowCoordinator(bus, None, lambda: 1, panel.append)
    assert shadow.poll() is False
    shadow.victron = Mock()
    shadow.victron.evaluate.return_value = dict(State="ready", Limit=2500)
    shadow.refresh()
    assert panel[-1]["State"] == "error"
    assert panel[-1]["Limit"] is None
    bus.broken = False
    shadow.refresh()
    assert panel[-1]["Limit"] == 2500


def test_health_paths_are_read_only_and_invalidated_when_modbus_disconnects(tmp_path):
    from dbus_huaweisun2000_pvinverter.pv_diagnostics import Alerts, Monitor, Sample

    timer = SpyTimeout()
    c = FakeConnectorForService()
    c.enable_diagnostics = Mock()
    c.diagnostic_sample = Sample(
        1, 512, [(500, 4)], 95, 45, 2, Alerts((0, 4, 0), 2062, 100)
    )
    monitor = Monitor({"alarms": True}, source="lab", path=tmp_path / "history.json")
    settings = FakeSettingsForService()
    settings.watch_gui_language = lambda callback: "uk"
    svc = m.DbusSun2000Service(
        "test.health",
        settings,
        m._build_dbus_paths(),
        c,
        service_factory=FakeService,
        timeout_add=timer.add,
        monitor=monitor,
    )
    assert timer.func() is False
    p = svc._dbusservice.paths
    assert p["/Diagnostics/Strings/1/Power"] == 2000
    assert "ізоляц" in p["/Diagnostics/Health/Message"].lower()
    assert not any(
        svc._dbusservice.meta[k]["writeable"]
        for k in p
        if k.startswith(("/Diagnostics/Strings/", "/Diagnostics/Health/"))
    )
    assert "/Ac/PowerLimit" not in p
    svc._on_gui_language("en")
    svc._update()
    assert "insulation" in p["/Diagnostics/Health/Message"].lower()
    c.getData = lambda: None
    svc._update()
    assert p["/Diagnostics/Strings/1/Power"] is None
    assert p["/Diagnostics/Health/Temperature"] is None
    assert p["/Diagnostics/Health/ActiveCodes"] is None
    assert p["/Diagnostics/Health/TemperatureMaxToday"] == 45
    assert timer.called == 4


def test_health_failure_keeps_the_pv_worker_running_without_meter_or_probe(monkeypatch):
    from concurrent.futures import Future
    from dbus_huaweisun2000_pvinverter.pv_diagnostics import Monitor

    class Immediate:
        def submit(self, fn):
            result = Future()
            result.set_result(fn())
            return result

    monkeypatch.setattr(m.GLib, "idle_add", lambda fn, *args: fn(*args), raising=False)
    c = FakeConnectorForService()
    c.enable_diagnostics = Mock()
    c.diagnostic_sample = None
    monitor = Monitor({}, source="test")
    timer = SpyTimeout()
    svc = m.DbusSun2000Service(
        "test.health",
        FakeSettingsForService(),
        m._build_dbus_paths(),
        c,
        service_factory=FakeService,
        timeout_add=timer.add,
        monitor=monitor,
        read_executor=Immediate(),
    )
    monitor.update = Mock(side_effect=ValueError("broken history"))
    for i in range(1, 4):
        timer.func()
        assert svc._dbusservice.paths["/UpdateIndex"] == i
        assert timer.called == i + 2


def test_reentered_timeout_cannot_queue_a_second_poll_before_probe_finishes(
    monkeypatch,
):
    from concurrent.futures import Future

    work = []
    replies = []

    def submit(operation):
        future = Future()
        work.append((operation, future))
        return future

    def respond():
        operation, future = work.pop()
        future.set_result(operation())
        callback, result = replies.pop()
        callback(result)

    monkeypatch.setattr(
        m.GLib, "idle_add", lambda cb, arg: replies.append((cb, arg)), raising=False
    )
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, power_probe=1)
    connector = FakeConnectorForService()
    connector.getData = lambda: {
        "/Diagnostics/DeviceStatus": 512,
        "/Ac/MaxPower": 30000,
    }
    connector.invSun2000 = types.SimpleNamespace(
        read_range=lambda addr, **kw: bytes(kw["quantity"] * 2)
    )
    service = m.DbusSun2000Service(
        "test.overlap",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    assert timer.func() is False
    for _ in range(3):  # PV, meter, then the readiness probe
        assert service._update() is False
        assert len(work) == 1
        assert timer.called == 2
        respond()
    assert not work and not replies
    assert timer.called == 3
    assert service._dbusservice.paths["/UpdateIndex"] == 1
    assert timer.func() is False
    assert len(work) == 1


def test_worker_rejection_cannot_permanently_wedge_the_cycle(monkeypatch):
    from concurrent.futures import Future

    pending = []

    def submit(operation):
        if not pending:
            pending.append("retry")
            raise RuntimeError("worker unavailable")
        result = Future()
        result.set_result(operation())
        return result

    monkeypatch.setattr(m.GLib, "idle_add", lambda fn, *args: fn(*args), raising=False)
    timer = SpyTimeout()
    settings = FakeSettingsForService()
    settings.values.update(power_probe=1)
    connector = FakeConnectorForService()
    connector.invSun2000 = types.SimpleNamespace(read_range=Mock())
    service = m.DbusSun2000Service(
        "test.rejected",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeService,
        timeout_add=timer.add,
        read_executor=types.SimpleNamespace(submit=submit),
    )
    timer.func()
    assert service._dbusservice.paths["/Connected"] == 0
    assert timer.called == 3 and timer.ms == 5000
    timer.func()
    assert service._dbusservice.paths["/Connected"] == 1
    assert timer.called == 4
    assert connector.calls == 1


def test_future_or_expired_gx_values_never_acquire_a_new_timestamp(monkeypatch):
    from dbus_huaweisun2000_pvinverter import shadow_coordinator

    bus = FakeService("test.gx")
    reader = types.SimpleNamespace(snapshot=(100, {}))
    shadow = m.ShadowCoordinator(bus, reader, lambda: 1, Mock())
    now = 100
    monkeypatch.setattr(
        shadow_coordinator,
        "time",
        types.SimpleNamespace(monotonic=lambda: now, time=lambda: 1700000000 + now),
    )
    for now, expected in [
        (99, None),
        (100, 1700000100),
        (105, 1700000100),
        (105.01, None),
    ]:
        shadow.refresh()
        assert bus.paths[m.victron_shadow.ROOT + "GxTimestamp"] == expected


def test_boolean_ac_sample_does_not_enable_idle_polling():
    from dbus_huaweisun2000_pvinverter.polling import idle_sample

    assert not idle_sample({"/Ac/Power": True})


@pytest.mark.parametrize("version,part,expected", [(None, None, None), (0, "part", 0)])
def test_missing_hardware_identity_does_not_invent_an_inverter_model(
    version, part, expected
):
    service, _ = build_service(hardware_version=version, partnumber=part)
    assert service._dbusservice.paths["/HardwareVersion"] == expected
