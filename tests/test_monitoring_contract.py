"""Public D-Bus schema and API behavior of the deployed monitoring workflow."""

from pathlib import Path
from driver_lab.monitoring import monitor
from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter

import pytest

CONTRACT = Path(__file__).with_name("monitoring_paths.txt")


def schema(service):
    bus = service._dbusservice
    return [
        f"{name} {type(value).__name__} "
        + ("rw" if bus.meta[name]["writeable"] else "ro")
        for name, value in sorted(bus.paths.items())
    ]


def test_paths_initial_types_and_access_match_published_monitoring_contract(tmp_path):
    with HistoryWriter() as writer:
        service, _, _, _ = monitor(tmp_path, writer=writer)
        assert schema(service) == CONTRACT.read_text().splitlines()


def test_monitoring_order_throttling_and_invalidation(tmp_path):
    service, device, reads, timer = monitor(tmp_path)
    service.diagnostics.meter._clock = service.diagnostics.probe.clock = lambda: 100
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
