"""Replay synchronized PV and three-phase meter CSV samples, positive for import."""

from __future__ import annotations

import argparse
import csv
import math
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dbus_huaweisun2000_pvinverter.power_shadow import (  # noqa: E402
    PowerShadow,
    empty,
    meter_only,
)

HEADER = "timestamp,pv_w,max_w,device_status,grid_w,l1_w,l2_w,l3_w"


def replay(source: Iterable[str]) -> Iterator[Row]:
    rows = csv.reader(source)
    if next(rows, None) != HEADER.split(","):
        raise ValueError(f"Expected CSV header {HEADER}")
    model = PowerShadow()
    previous: float = 0
    for row in rows:
        try:
            stamp, watts, maximum, status, *flows = row
            now = float(stamp)
            grid, l1, l2, l3 = map(float, flows)
            pv = None
            if watts or maximum or status:
                if not (watts and maximum and status):
                    raise ValueError(
                        "Supply all three inverter fields or leave them blank"
                    )
                pv = {
                    "/Ac/Power": float(watts),
                    "/Ac/MaxPower": float(maximum),
                    "/Ac/NumberOfPhases": 3,
                    "/Diagnostics/DeviceStatus": int(status),
                }
        except ValueError as exc:
            raise ValueError(f"Invalid sample at line {rows.line_num}: {exc}") from exc
        if not math.isfinite(now) or now <= previous:
            raise ValueError(
                f"Expected an increasing timestamp at line {rows.line_num}"
            )
        previous = now
        # Convert Victron import-positive CSV to the driver's native meter inputs.
        meter = {
            "LastUpdateTimestamp": now,
            "Type": 1,
            "State": "online",
            "Power": -grid,
            "L1/Power": -l1,
            "L2/Power": -l2,
            "L3/Power": -l3,
        }
        if pv is None:
            model.reset("meter-only")
            reading = meter_only(meter)
        else:
            result = model.update(pv, now, meter, now)
            assert result is not None
            reading = result
        yield {"timestamp": stamp, **reading}
    if not previous:
        raise ValueError("No samples found")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", nargs="?", type=Path)
    args = parser.parse_args()
    writer = csv.DictWriter(sys.stdout, ["timestamp", *empty("")], lineterminator="\n")
    try:
        stream = (
            args.file.open(encoding="utf-8-sig", newline="")
            if args.file
            else nullcontext(sys.stdin)
        )
        with stream as source:
            rows = replay(source)
            first = next(rows)
            writer.writeheader()
            writer.writerow(first)
            writer.writerows(rows)
    except (ValueError, csv.Error, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
