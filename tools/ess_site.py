"""Deterministic one-second inputs for the isolated hub4control lab."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Phases, Row


@dataclass(frozen=True)
class Point:
    loads: Phases = (2000, 3000, 4000)
    available: int = 12000
    ccl: float = 0
    dcl: float = 320
    mppt: float = 0
    connected: bool = True


# Changes persist until the next event affecting that input. All loads are W.
PROFILES = {
    "return": (
        (0, "baseline", {}),
        (5, "generator", dict(available=2000)),
        (10, "brief-grid", {}),
        (20, "island", {}),
        (24, "grid-bounce", {}),
        (28, "island-again", dict(loads=(3000, 4000, 5000))),
        (32, "grid-pump-on", {}),
        (44, "sun", dict(available=14000)),
        (50, "pump-off", dict(loads=(1000, 2000, 3000))),
        (70, "load-return", dict(loads=(3000, 4000, 5000))),
        (105, "shed-11kw", dict(loads=(300, 300, 400))),
        (120, "charge", dict(ccl=200, mppt=4000)),
        (125, "transfer", dict(loads=(2000, 3000, 4000))),
        (130, "mixed-return", {}),
        (157, "shed-6kw", dict(loads=(1000,) * 3)),
        (160, "limited-charge", dict(ccl=40)),
        (167, "charge-blocked", dict(ccl=0)),
        (180, "bms-loss", dict(connected=False)),
        (183, "bms-restored", dict(connected=True)),
    ),
    "house": (
        (0, "baseline", {}),
        (16, "pump-on", dict(loads=(4000, 5000, 6000))),
        (32, "l1-on", dict(loads=(7000, 5000, 6000))),
        (46, "pump-off", dict(loads=(5000, 3000, 4000))),
        (60, "cloud", dict(available=2000)),
        (68, "sun", dict(available=14000)),
        (90, "shed-9kw", dict(loads=(1000, 1000, 1000))),
        (105, "deep-cloud", dict(available=1000)),
        (115, "sun-again", dict(available=14000)),
        (125, "charge-enabled", dict(ccl=160)),
        (135, "mppt-on", dict(mppt=4000)),
        (142, "charge-blocked", dict(ccl=0)),
    ),
    "bms": (
        (0, "high-sun", dict(available=14000, ccl=200)),
        (5, "charge-blocked", dict(ccl=0)),
        (16, "charge-enabled", dict(ccl=160)),
        (26, "mppt-on", dict(mppt=4000)),
        (35, "charge-limited", dict(ccl=40)),
        (45, "bms-lost", dict(connected=False)),
        (54, "bms-restored", dict(connected=True, ccl=100)),
        (65, "discharge-blocked", dict(dcl=0)),
        (74, "normal", dict(dcl=320)),
    ),
}


def point(name: str, second: int) -> Point:
    current = Point()
    for t, _, changes in PROFILES[name]:
        if t > second:
            break
        current = replace(current, **changes)
    return current


def events(name: str, rows: list[Row]) -> list[Row]:
    """Attribute each second once, including the first sample after a change."""
    result: list[Row] = []
    for start, label, _ in PROFILES[name]:
        if start >= len(rows):
            break
        if result:
            result[-1]["end"] = start
        result.append(dict(event=label, start=start, end=len(rows)))
    for event in result:
        segment = rows[max(1, event["start"]) : event.pop("end")]
        if not segment:
            continue
        export = [max(0, -sum(s["grid_w"])) for s in segment]
        event.update(
            seconds=len(segment),
            pv_w=segment[0]["pv_w"],
            peak_export_w=round(max(export), 2),
            net_export_wh=round(sum(export) / 3600, 4),
            export_seconds=sum(w > 1 for w in export),
            peak_phase_export_w=max(max(0, -min(s["grid_w"])) for s in segment),
            battery_w=segment[0]["battery_w"],
            rises=sum(s.get("action") == "raise" for s in segment),
        )
    return result
