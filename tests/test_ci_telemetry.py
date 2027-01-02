import importlib.util
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[1] / "docker" / "check_telemetry.py"
spec = importlib.util.spec_from_file_location("check_telemetry", HELPER)
telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(telemetry)


@pytest.fixture
def snapshot():
    return {
        "/Diagnostics/SuccessCount": 1,
        "/Connected": 1,
        "/StatusCode": 7,
        "/Diagnostics/DeviceStatus": 512,
        "/Ac/Power": 5800.0,
        "/Dc/Power": 6200.0,
        "/Diagnostics/SmartMeter/State": "online",
        "/Diagnostics/SmartMeter/Status": 1,
        "/Diagnostics/SmartMeter/Power": -1050,
        "/Diagnostics/SmartMeter/L3/Power": 250,
        "/Diagnostics/SmartMeter/Energy/Export": 123.45,
        "/Diagnostics/SmartMeter/Energy/Import": 678.90,
    }


def test_accepts_successful_simulator_measurements(snapshot):
    telemetry.validate_snapshot(snapshot)


@pytest.mark.parametrize(
    "path,value",
    [
        ("/Diagnostics/SuccessCount", 0),
        ("/Connected", 0),
        ("/StatusCode", 8),
        ("/Diagnostics/DeviceStatus", None),
        ("/Ac/Power", 0),
        ("/Dc/Power", None),
        ("/Ac/Power", float("nan")),
        ("/Diagnostics/SmartMeter/Power", 1050),
        ("/Diagnostics/SmartMeter/State", "offline"),
        ("/Diagnostics/SmartMeter/Energy/Import", 123.45),
    ],
)
def test_rejects_startup_only_disconnected_or_incorrect_measurements(
    snapshot, path, value
):
    snapshot[path] = value
    with pytest.raises(ValueError):
        telemetry.validate_snapshot(snapshot)


def test_compose_inverter_has_a_stable_identity_without_starting_tcp(monkeypatch):
    import runpy
    import struct
    from unittest.mock import Mock

    from dbus_huaweisun2000_pvinverter.device_identity import known

    start = Mock()
    monkeypatch.setattr("pymodbus.server.sync.StartTcpServer", start)
    monkeypatch.setenv("MODBUS_SIM_UNIT", "1")
    runpy.run_path(str(HELPER.with_name("modbus_sim.py")))
    context = start.call_args.args[0][1]

    def field(address, count):
        words = context.getValues(3, address, count=count)
        return struct.pack(f">{count}H", *words).rstrip(b"\x00").decode("ascii")

    serial, model = field(30015, 10), field(30000, 15)
    assert known(serial, model)
    assert serial == "LAB-PV-0001" and model == "SUN2000-10KTL-M1"
    assert field(30035, 15) == "LAB-V1"
    assert context.getValues(3, 30075, count=2) == [0, 10000]
