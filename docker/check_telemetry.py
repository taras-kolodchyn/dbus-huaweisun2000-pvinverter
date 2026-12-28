"""Require real simulator measurements from the running driver's D-Bus service."""

import math
import time

EXPECTED_VALUES = {
    "/Ac/Power": 5800.0,
    "/Dc/Power": 6200.0,
    "/StatusCode": 7,
    "/Diagnostics/DeviceStatus": 512,
    "/Diagnostics/SmartMeter/Status": 1,
    "/Diagnostics/SmartMeter/Power": -1050,
    "/Diagnostics/SmartMeter/L3/Power": 250,
    "/Diagnostics/SmartMeter/Energy/Export": 123.45,
    "/Diagnostics/SmartMeter/Energy/Import": 678.90,
}
PATHS = (
    "/Diagnostics/SuccessCount",
    "/Connected",
    "/Diagnostics/SmartMeter/State",
    *EXPECTED_VALUES,
)
INDICATOR_SERVICE = "com.victronenergy.switch.huawei_smart_meter"


def validate_snapshot(snapshot):
    if snapshot.get("/Diagnostics/SuccessCount", 0) < 1:
        raise ValueError("No successful Modbus poll")
    if snapshot.get("/Connected") != 1:
        raise ValueError("Driver is disconnected")
    if snapshot.get("/Diagnostics/SmartMeter/State") != "online":
        raise ValueError("Smart Meter is unavailable or incomplete")
    for path, expected in EXPECTED_VALUES.items():
        try:
            matches = math.isclose(float(snapshot[path]), expected, abs_tol=0.1)
        except (KeyError, TypeError, ValueError):
            matches = False
        if not matches:
            raise ValueError(
                f"Unexpected simulator value for {path}: {snapshot.get(path)}"
            )


def validate_indicators(values):
    if any(
        p.startswith(("/Ac/", "/Dc/", "/SwitchableOutput/", "/Role")) for p in values
    ):
        raise ValueError("Unexpected power or output path on indicator service")
    expected = {
        "/CustomName": "Huawei Smart Meter",
        "/Connected": 1,
        "/ProductId": 0xC069,
    }
    for index, value in enumerate((1, -1050, -800, -500, 250, 678.9, 123.45, 50.01)):
        path = f"/GenericInput/{index}/"
        expected[path + "Value"] = value
        expected[path + "Status"] = 0
        expected[path + "Settings/Group"] = "Huawei Smart Meter"
        expected[path + "Settings/ShowUIInput"] = 6
        expected[path + "Settings/Type"] = int(index != 0)
    for path, value in expected.items():
        if values.get(path) != value:
            raise ValueError(f"Unexpected indicator {path}: {values.get(path)}")
    labels = values.get("/GenericInput/0/Settings/Labels")
    if not isinstance(labels, list) or len(labels) < 2 or labels[1] != "Online":
        raise ValueError(f"Invalid meter status labels: {labels}")


def main():
    import dbus

    bus = dbus.SystemBus()
    deadline = time.monotonic() + 60
    last_error = "Service not available"
    while time.monotonic() < deadline:
        try:
            snapshot = {}
            for path in PATHS:
                item = bus.get_object(
                    "com.victronenergy.pvinverter.sun2000", path, introspect=False
                )
                snapshot[path] = item.get_dbus_method(
                    "GetValue", "com.victronenergy.BusItem"
                )(timeout=2)
            validate_snapshot(snapshot)
            display = bus.get_object(INDICATOR_SERVICE, "/", introspect=False)
            items = display.get_dbus_method("GetItems", "com.victronenergy.BusItem")(
                timeout=2
            )
            values = {path: item["Value"] for path, item in items.items()}
            validate_indicators(values)
            assignment = bus.get_object(
                "com.victronenergy.settings",
                "/Settings/Devices/HuaweiSUN2000Meter/ClassAndVrmInstance",
                introspect=False,
            ).get_dbus_method("GetValue", "com.victronenergy.BusItem")(timeout=2)
            if assignment == "switch:100":
                raise ValueError(
                    "Indicator service reused the simulator switch instance"
                )
            if assignment != f"switch:{values.get('/DeviceInstance')}":
                raise ValueError("Indicator instance differs from LocalSettings")
        except (dbus.DBusException, ValueError) as error:
            last_error = str(error)
            time.sleep(0.5)
        else:
            print(f"Verified simulator telemetry: {snapshot}", flush=True)
            print(
                f"Verified eight Huawei Smart Meter indicators on {assignment}",
                flush=True,
            )
            return
    raise SystemExit(f"Telemetry check timed out: {last_error}")


if __name__ == "__main__":
    main()
