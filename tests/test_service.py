"""Venus service behavior."""

import logging
import types
import pytest
from driver_lab.bus import FakeDBus
from driver_lab.service import FakeSettingsForService, SpyTimeout, build_service, m


def test_register_called_and_timeout_scheduled():
    spy = SpyTimeout()
    svc, _ = build_service(timeout_impl=spy.add)
    assert isinstance(svc._dbusservice, FakeDBus)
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
    assert paths["/Ac/Power"]["initial"] is None
    assert callable(paths["/Ac/Power"]["textformat"])
    assert paths["/Ac/MaxPower"]["initial"] is None
    assert paths["/Status"]["initial"] == ""
    assert "textformat" not in paths["/Status"]


def test_basic_required_paths_and_defaults():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    assert p["/Role"] == "pvinverter"
    assert "/Ac/PowerLimit" not in p  # Only the isolated simulator handles limits.
    assert p["/StatusCode"] is None
    assert p["/Connected"] == 0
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
        service_factory=FakeDBus,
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
    assert m.bootstrap.unconfigured("255.255.255.255") is True
    assert m.bootstrap.unconfigured("0.0.0.0") is True
    assert m.bootstrap.unconfigured("") is True
    assert m.bootstrap.unconfigured("192.168.1.20") is False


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
    from unittest.mock import Mock

    disconnected = Mock()
    settings.dbus_conn = Mock()

    class Loop:
        def run(self):
            if settings.get("modbus_host") == "0.0.0.0":
                settings.set("modbus_host", "test.invalid")
                return
            if services and oneshot is None:
                assert [ms for ms, *_ in timer if ms != 50] == [10000]
                return
            import time

            if timer[-1][0] == 50:
                time.sleep(0.001)
            _, callback, args = timer[-1]
            assert not callback(*args)

        def quit(self):
            if timer[-1][0] != 50:
                stopped.append(timer[-1][0])

    class Collector:
        def __init__(self, host, port, modbus_unit, power_correction_factor):
            self.host = host
            self.invSun2000 = types.SimpleNamespace(disconnect=disconnected)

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
    monkeypatch.setattr(m.bootstrap, "ModbusDataCollector2000Delux", Collector)

    def service(**kwargs):
        services.append(kwargs)
        return types.SimpleNamespace(diagnostics=types.SimpleNamespace(reader=None))

    monkeypatch.setattr(m, "DbusSun2000Service", service)
    monkeypatch.setattr(m, "DBusGMainLoop", lambda **kw: None)
    monkeypatch.setattr(
        m.lifecycle,
        "GLib",
        types.SimpleNamespace(
            MainLoop=Loop,
            unix_signal_add=lambda priority, signum, cb: signum,
            source_remove=Mock(),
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
    disconnected.assert_called_once()
    settings.dbus_conn.close.assert_called_once()
    (service,) = services
    assert service["serialnumber"] == "fake"
    assert service["model_id"] == 42
    assert service["data_connector"].topology == "Three-phase"
    assert "/Ac/PowerLimit" not in service["paths"]
    with pytest.raises(RuntimeError):
        service["read_executor"].submit(lambda: None)


def test_startup_handles_invalid_product_identity_and_missing_hardware():
    service, _ = build_service(model_id="?", hardware_version=None, partnumber="PN")
    assert service._dbusservice.paths["/ProductId"] == 0
    assert service._dbusservice.paths["/HardwareVersion"] == "PN"


def test_first_ac_input_is_a_valid_position():
    service, _ = build_service()
    assert service._handlechangedvalue("/Position", 0)
    assert service._settings.get("position") == 0


@pytest.mark.parametrize("version,part,expected", [(None, None, None), (0, "part", 0)])
def test_missing_hardware_identity_does_not_invent_an_inverter_model(
    version, part, expected
):
    service, _ = build_service(hardware_version=version, partnumber=part)
    assert service._dbusservice.paths["/HardwareVersion"] == expected
