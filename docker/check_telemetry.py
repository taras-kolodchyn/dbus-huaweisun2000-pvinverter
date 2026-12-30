"""Require real simulator measurements from the running driver's D-Bus service."""

import math
import re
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
SELECTOR = "/SwitchableOutput/output_1/"
PERIODS = ["Today", "Yesterday", "This week", "This month", "This year", "All time"]
BUTTONS = tuple(f"/SwitchableOutput/output_{i}/" for i in range(2, 8))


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


def validate_indicators(values, period=0):
    if any(
        p.startswith(("/Ac/", "/Dc/", "/Role"))
        or (
            p.startswith("/SwitchableOutput/")
            and not p.startswith((SELECTOR, *BUTTONS))
        )
        for p in values
    ):
        raise ValueError("Unexpected power or output path on indicator service")
    history = "/GenericInput/9/"
    # A fresh simulator usually starts partway through the day. A run started
    # within the midnight grace period can also have a complete period.
    partial = period not in (1, 5) and values.get(history + "Value") == 1
    visible = period == 1 or partial
    label = values.get(history + "Settings/PrimaryLabel", "")
    if partial and not re.fullmatch(
        r"(?:Since \d{1,2} [A-Z][a-z]{2} \d\d:\d\d|"
        r"\d{1,2} [A-Z][a-z]{2} \d\d:\d\d–\d\d:\d\d)",
        label,
    ):
        raise ValueError(f"Missing coverage times: {label}")
    if period == 1 and not re.fullmatch(r"\d{1,2} [A-Z][a-z]{2}", label):
        raise ValueError(f"Missing local date for yesterday: {label}")
    expected = {
        "/CustomName": "Huawei Smart Meter",
        "/Connected": 1,
        "/ProductId": 0xC069,
        SELECTOR + "Settings/Group": "Huawei Smart Meter",
        SELECTOR + "Settings/Type": 6,
        SELECTOR + "Settings/ValidTypes": 64,
        SELECTOR + "Settings/Labels": PERIODS,
        SELECTOR + "Settings/ShowUIControl": 0,
        SELECTOR + "Dimming": period,
        history + "Settings/ShowUIInput": 6 if visible else 0,
        history + "Settings/Labels": ["No data", "Partial"],
        history + "Value": int(partial),
        history + "Status": int(not visible),
    }
    for i, button in enumerate(BUTTONS):
        marker = " ●" if i == period else ""
        expected[button + "State"] = 0
        expected[button + "Settings/Group"] = "Huawei · Energy period"
        expected[button + "Settings/Type"] = 0
        expected[button + "Settings/ShowUIControl"] = 6
        expected[button + "Settings/CustomName"] = f"{i + 1}. {PERIODS[i]}{marker}"
    imported, exported, balance = (678.9, 123.45, 555.45) if period == 5 else (0, 0, 0)
    for index, value in enumerate(
        (1, 1050, 800, 500, -250, imported, exported, 50.01, balance)
    ):
        path = f"/GenericInput/{index}/"
        if period == 1 or (period and index not in (5, 6, 8)):
            expected[path + "Settings/ShowUIInput"] = 0
            expected[path + "Status"] = 1
            if index in (1, 2, 3, 4, 8):
                path = f"/GenericInput/{index+10}/"
                expected[path + "Settings/ShowUIInput"] = 0
                expected[path + "Status"] = 1
            # A null Value removes the input from VRM's live channel map.
            expected[path + "Value"] = 0
            continue
        expected[path + "Value"] = value
        expected[path + "Status"] = 0
        expected[path + "Settings/Group"] = "Huawei Smart Meter"
        expected[path + "Settings/ShowUIInput"] = 0 if index == 0 else 6
        if index == 7:
            expected[path + "Settings/PrimaryLabel"] = "Meter online"
        if index in (1, 2, 3, 4, 8):
            remote = f"/GenericInput/{index+10}/"
            expected[path + "Settings/ShowUIInput"] = 2
            expected[remote + "Settings/ShowUIInput"] = 4
            expected[remote + "Value"] = value
        expected[path + "Settings/Type"] = int(index != 0)
        if 1 <= index <= 4:
            expected[path + "Settings/PrimaryLabel"] = (
                '<font color="#69c65e">• Export</font>' if value < 0 else "Import"
            )
            expected[remote + "Settings/PrimaryLabel"] = (
                "✳️ Export" if value < 0 else "Import"
            )
    for path, value in expected.items():
        if values.get(path) != value:
            raise ValueError(f"Unexpected indicator {path}: {values.get(path)}")
    labels = values.get("/GenericInput/0/Settings/Labels")
    if not isinstance(labels, list) or len(labels) < 2 or labels[1] != "Online":
        raise ValueError(f"Invalid meter status labels: {labels}")
    for flag in (2, 4):
        cards = sum(
            bool(value & flag)
            for path, value in values.items()
            if path.endswith("/Settings/ShowUIInput")
        )
        if cards > 10:
            raise ValueError(f"Too many cards for two GX columns: {cards}")


def check_periods(bus, display):
    """Exercise the momentary buttons only on the disposable simulator."""
    write = bus.get_object(
        INDICATOR_SERVICE, SELECTOR + "Dimming", introspect=False
    ).get_dbus_method("SetValue", "com.victronenergy.BusItem")
    items = display.get_dbus_method("GetItems", "com.victronenergy.BusItem")
    if write(6, timeout=3) == 0:
        raise ValueError("Hidden selector accepted an out-of-range period")
    for period in (1, 5, 0, 2, 3, 4, 0):
        press = bus.get_object(
            INDICATOR_SERVICE, BUTTONS[period] + "State", introspect=False
        ).get_dbus_method("SetValue", "com.victronenergy.BusItem")
        if press(1, timeout=3) != 0 or press(0, timeout=3) != 0:
            raise ValueError(f"Button rejected {PERIODS[period]}")
        values = {p: item["Value"] for p, item in items(timeout=3).items()}
        validate_indicators(values, period)
        for index in (5, 6, 8, 18):
            label = values[f"/GenericInput/{index}/Settings/PrimaryLabel"]
            if label != PERIODS[period]:
                raise ValueError(f"Stale period label {label}")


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
            check_periods(bus, display)
            print(f"Verified simulator telemetry: {snapshot}", flush=True)
            print(
                f"Verified six Huawei Smart Meter periods and balance on {assignment}",
                flush=True,
            )
            return
    raise SystemExit(f"Telemetry check timed out: {last_error}")


if __name__ == "__main__":
    main()
