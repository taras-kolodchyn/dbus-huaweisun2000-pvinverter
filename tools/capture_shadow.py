"""Stream paired CSV or extended Shadow Mode JSON lines from the GX D-Bus."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any
    from simulation_types import Row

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


def samples(get_value: Callable[..., Any], count: int) -> Iterator[list[Any]]:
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=1)
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Capture one JSON record per second including GX telemetry and outages",
    )
    args = parser.parse_args()
    import dbus

    try:
        bus = dbus.SystemBus()
        proxy = bus.get_object(
            SERVICE,
            "/" if args.extended else "/Diagnostics/Shadow",
            introspect=False,
            follow_name_owner_changes=args.extended,
        )
        item = dbus.Interface(proxy, "com.victronenergy.BusItem")
        if args.extended:
            for record in extended_samples(
                lambda: item.GetValue(timeout=3), args.samples, dbus.DBusException
            ):
                print(
                    json.dumps(record, allow_nan=False, separators=(",", ":")),
                    flush=True,
                )
            return
        writer = csv.writer(sys.stdout, lineterminator="\n")
        for row in samples(item.GetValue, args.samples):
            writer.writerow(row)
            sys.stdout.flush()
    except (KeyError, TypeError, ValueError, dbus.DBusException) as exc:
        parser.error(str(exc))


PV_KEYS = (
    "Connected",
    "Ac/Power",
    "Ac/MaxPower",
    "Ac/NumberOfPhases",
    "Diagnostics/LastUpdateTimestamp",
    "Diagnostics/DeviceStatus",
)


def extended_samples(
    get_value: Callable[..., Any], count: int, bus_error: type[Exception] = OSError
) -> Iterator[Row]:
    """Keep only PV inputs and the numeric/diagnostic Shadow subtree."""
    if count < 1:
        raise ValueError("Expected a positive sample count")

    def scalar(value: object) -> float | str | None:
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value if isinstance(value, (str, int, float)) else None

    due = time.monotonic()
    for i in range(count):
        if i:
            time.sleep(max(0, due - time.monotonic()))
        due = max(due + 1, time.monotonic() + 0.95)
        try:
            root = {str(k).lstrip("/"): v for k, v in get_value().items()}
        except bus_error:
            yield dict(version=1, timestamp=time.time(), error="bus-unavailable")
            continue
        prefix = "Diagnostics/Shadow/"
        if prefix + "Victron/State" not in root:
            raise ValueError("Extended Shadow Mode is unavailable")
        yield dict(
            version=1,
            timestamp=time.time(),
            pv={k: scalar(root.get(k)) for k in PV_KEYS},
            shadow={
                k[len(prefix) :]: scalar(v)
                for k, v in root.items()
                if k.startswith(prefix)
            },
        )


if __name__ == "__main__":
    main()
