"""Venus service shadow behavior."""

import types
import pytest
from unittest.mock import Mock
from dbus_huaweisun2000_pvinverter import victron_shadow
from dbus_huaweisun2000_pvinverter.gx_events import SIGNALS
from dbus_huaweisun2000_pvinverter.shadow_coordinator import ShadowCoordinator
from driver_lab.bus import FakeDBus
from driver_lab.service import (
    FakeConnectorForService,
    FakeSettingsForService,
    SequencedConnector,
    SpyTimeout,
    build_service,
    m,
)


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
        service_factory=FakeDBus,
        timeout_add=SpyTimeout().add,
    )
    paths = svc._dbusservice.paths
    assert paths.get(root + "State") == "waiting"
    panel = "/Diagnostics/PowerControl/"
    assert paths[panel + "ShadowMode"] == 1
    assert paths[panel + "MaxPower"] is None
    assert not any(k.startswith("/Diagnostics/PowerReadiness/") for k in paths)
    clock = Mock(return_value=0)
    svc.diagnostics.meter._clock = clock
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

    bus = FakeDBus("test.service")
    reader = types.SimpleNamespace(signals=SIGNALS, snapshot=None)
    shadow = ShadowCoordinator(bus, reader, lambda: 2, Mock())
    clock = types.SimpleNamespace(
        monotonic=Mock(side_effect=[22, 23, 24, 30]),
        time=Mock(side_effect=[1022, 1024.1]),
    )
    monkeypatch.setattr(shadow_coordinator, "time", clock)
    root = victron_shadow.ROOT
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
        service_factory=FakeDBus,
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
        service_factory=FakeDBus,
        timeout_add=SpyTimeout().add,
    )
    paths = svc._dbusservice.paths = FaultyPaths(svc._dbusservice.paths)
    svc.diagnostics.meter.poll = Mock(return_value={"State": "online", "Power": 700})
    svc.diagnostics.shadow.model.update = Mock(
        return_value={"State": "active", "Total/Limit": 100}
    )
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "error"
    assert paths["/Diagnostics/Shadow/Total/Limit"] is None
    svc.diagnostics.shadow.model.update.side_effect = ValueError(
        "test calculation error"
    )
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "error"
    connector.power_sample_valid = False
    svc._update()
    assert paths["/Diagnostics/Shadow/State"] == "invalid-power"
    assert paths["/Connected"] == 1
    assert paths["/Ac/Power"] == 100
    assert paths["/Diagnostics/SmartMeter/Power"] == 700
    assert connector.calls == 3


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
        service_factory=FakeDBus,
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
        service_factory=FakeDBus,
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
        service_factory=FakeDBus,
        timeout_add=timer.add,
    )
    svc.diagnostics.meter.poll = Mock(return_value={"State": "online", "Power": 150})
    svc.diagnostics.probe.poll = Mock(side_effect=TimeoutError("busy"))
    svc.diagnostics.shadow.victron.observe = Mock(
        side_effect=ValueError("invalid pair")
    )
    svc.diagnostics.shadow._publish_shadow = Mock(side_effect=RuntimeError("busy bus"))
    svc.diagnostics.indicators = types.SimpleNamespace(
        publish=Mock(side_effect=RuntimeError("busy"))
    )
    svc._update()
    paths = svc._dbusservice.paths
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/SmartMeter/Power"] == 150
    assert paths["/Diagnostics/PowerControl/PowerControl"] == 0
    assert timer.called == 2
    svc.diagnostics.shadow.victron.evaluate = Mock(
        side_effect=ValueError("missing values")
    )
    svc.diagnostics.shadow.refresh()
    assert paths[victron_shadow.ROOT + "State"] == "error"
    assert paths[victron_shadow.ROOT + "Limit"] is None
    svc._update()
    assert paths["/Diagnostics/SuccessCount"] == 2
    assert timer.called == 3
    assert "/Ac/PowerLimit" not in paths


def test_failed_victron_publication_invalidates_panel_limit_before_recovery():
    class InterruptedService(FakeDBus):
        broken = True

        def __exit__(self, *args):
            if self.broken:
                raise RuntimeError("flush failed")

    svc, _ = build_service()
    assert svc.diagnostics.poll_victron() is False
    bus = InterruptedService("test.shadow")
    panel = []
    shadow = ShadowCoordinator(bus, None, lambda: 1, panel.append)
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
        service_factory=FakeDBus,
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
    svc.diagnostics.on_gui_language("en")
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
        service_factory=FakeDBus,
        timeout_add=timer.add,
        monitor=monitor,
        read_executor=Immediate(),
    )
    monitor.update = Mock(side_effect=ValueError("broken history"))
    for i in range(1, 4):
        timer.func()
        assert svc._dbusservice.paths["/UpdateIndex"] == i
        assert timer.called == i + 2


def test_future_or_expired_gx_values_never_acquire_a_new_timestamp(monkeypatch):
    from dbus_huaweisun2000_pvinverter import shadow_coordinator

    bus = FakeDBus("test.gx")
    reader = types.SimpleNamespace(signals=SIGNALS, snapshot=(100, {}))
    shadow = ShadowCoordinator(bus, reader, lambda: 1, Mock())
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
        assert bus.paths[victron_shadow.ROOT + "GxTimestamp"] == expected
