"""Venus service meter behavior."""

import types
import pytest
from unittest.mock import Mock
from driver_lab.bus import FakeDBus
from driver_lab.service import (
    FakeConnectorWithStatus,
    FakeSettingsForService,
    SequencedConnector,
    SpyTimeout,
    m,
)


@pytest.mark.parametrize("preloaded", [False, True])
@pytest.mark.parametrize("shadow_mode", [0, 1])
def test_indicator_service_reuses_samples_and_has_no_writable_paths(
    tmp_path, monkeypatch, shadow_mode, preloaded
):
    monkeypatch.setattr(
        "dbus_huaweisun2000_pvinverter.diagnostics.STATE_FILE", tmp_path / "meter.json"
    )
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
        services[name] = FakeDBus(name, **kwargs)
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
    from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy

    energy = MeterEnergy(tmp_path / "meter.json") if preloaded else None
    svc = m.DbusSun2000Service(
        pv_name,
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=create_service,
        energy=energy,
        timeout_add=SpyTimeout().add,
    )
    if preloaded:
        settings.get_meter_timezone.assert_not_called()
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
    svc.diagnostics.meter._clock = clock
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
        service_factory=FakeDBus,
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
        service_factory=FakeDBus,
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
        service_factory=FakeDBus,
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
    svc.diagnostics.meter._clock = clock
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
