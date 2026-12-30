"""Print paired Shadow Mode readings from the local GX D-Bus as replay CSV."""

import argparse
import csv
import sys
import time

SERVICE = "com.victronenergy.pvinverter.sun2000"
COLUMNS = {
    "timestamp": "LastUpdateTimestamp",
    "pv_w": "Generation",
    "max_w": "MaxPower",
    "device_status": "DeviceStatus",
    "grid_w": "GridPower",
    "l1_w": "L1/GridPower",
    "l2_w": "L2/GridPower",
    "l3_w": "L3/GridPower",
}


def samples(get_value, count):
    """Read the entire subtree in one call to avoid mixing different polls."""
    if count < 1:
        raise ValueError("Expected a positive sample count")
    last = None
    while count:
        snapshot = get_value()
        state = snapshot.get("State")
        if state != "active":
            raise ValueError(f"Shadow Mode is unavailable ({state})")
        stamp = snapshot["LastUpdateTimestamp"]
        if not 0 <= time.time() - stamp <= 12 or (last is not None and stamp < last):
            raise ValueError("Invalid or stale Shadow Mode timestamp")
        if stamp != last:
            if last is None:
                yield list(COLUMNS)
            yield [snapshot[key] for key in COLUMNS.values()]
            last = stamp
            count -= 1
        if count:
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=1)
    args = parser.parse_args()
    import dbus

    try:
        bus = dbus.SystemBus()
        proxy = bus.get_object(SERVICE, "/Diagnostics/Shadow")
        item = dbus.Interface(proxy, "com.victronenergy.BusItem")
        writer = csv.writer(sys.stdout, lineterminator="\n")
        for row in samples(item.GetValue, args.samples):
            writer.writerow(row)
            sys.stdout.flush()
    except (KeyError, TypeError, ValueError, dbus.DBusException) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
