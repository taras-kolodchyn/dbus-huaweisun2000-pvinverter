"""Public D-Bus schema and API behavior of the deployed monitoring workflow."""

from pathlib import Path
from types import SimpleNamespace

import pytest

CONTRACT = Path(__file__).with_name("monitoring_paths.txt")


def monitor(tmp_path, worker=None):
    from test_service import FakeService, FakeSettingsForService, SpyTimeout, m

    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, power_probe=1, shadow_mode=1)
    reads = []

    def read(address, *, quantity, retries, retry_delay):
        reads.append((address, quantity, retries, retry_delay))
        if address == 37100:
            payload = bytearray(78)
            payload[1] = payload[51] = payload[77] = 1
            return bytes(payload)
        return b"\x03\xe8"

    def sample():
        reads.append("pv")
        return {
            "/Ac/Power": 14000,
            "/Ac/MaxPower": 30000,
            "/Ac/NumberOfPhases": 3,
            "/Diagnostics/DeviceStatus": 512,
        }

    device = SimpleNamespace(
        getData=sample,
        invSun2000=SimpleNamespace(read_range=read),
        enable_diagnostics=lambda **kw: None,
        diagnostic_sample=None,
        discard_sample=lambda: None,
    )
    timer = SpyTimeout()
    service = m.DbusSun2000Service(
        "test.contract",
        settings,
        m._build_dbus_paths(),
        device,
        timeout_add=timer.add,
        read_executor=worker,
        service_factory=FakeService,
        monitor=m.pv_diagnostics.Monitor(
            {"alarms": True}, source="offline", path=tmp_path / "health.json"
        ),
    )
    return service, device, reads, timer


def schema(service):
    bus = service._dbusservice
    return [
        f"{name} {type(value).__name__} "
        + ("rw" if bus.meta[name]["writeable"] else "ro")
        for name, value in sorted(bus.paths.items())
    ]


def test_paths_initial_types_and_access_match_published_monitoring_contract(tmp_path):
    service, _, _, _ = monitor(tmp_path)
    assert schema(service) == CONTRACT.read_text().splitlines()


def test_monitoring_order_throttling_and_invalidation(tmp_path):
    service, device, reads, timer = monitor(tmp_path)
    service._smart_meter._clock = service._probe.clock = lambda: 100
    paths = service._dbusservice.paths
    for _ in range(2):
        assert timer.func() is False
    assert reads == ["pv", (37100, 39, 1, 0), (40125, 1, 1, 0), "pv"]
    assert paths["/Diagnostics/Shadow/Total/Limit"] == 14000
    assert paths["/Diagnostics/PowerReadiness/R40125/Value"] == 100
    device.getData = lambda: None
    assert timer.func() is False
    assert len(reads) == 4
    assert paths["/Connected"] == 0
    assert paths["/Diagnostics/Shadow/Total/Limit"] is None
    assert paths["/Diagnostics/PowerReadiness/R40125/Value"] is None
    assert paths["/Diagnostics/SmartMeter/State"] == "inverter-offline"
    assert timer.ms == 5000
    assert "/Ac/PowerLimit" not in paths


@pytest.mark.parametrize("value", [True, False, [], {}])
def test_invalid_pv_samples_do_not_slow_polling(tmp_path, value):
    service, device, _, timer = monitor(tmp_path)
    device.getData = lambda: {"/Ac/Power": value}
    for _ in range(4):
        timer.func()
    assert service._dbusservice.paths["/Diagnostics/PollingMode"] == "active"
