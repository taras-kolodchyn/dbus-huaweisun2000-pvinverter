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
