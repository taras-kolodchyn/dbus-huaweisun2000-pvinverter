"""Identify isolated power steps from one-second lab traces, without plant settings."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from simulation_types import Row

TOLERANCE = 10  # W
TIMEOUT = 12  # seconds with confirmed limit and no measurable response


def _valid(row: Row, rating: int) -> bool:
    return (
        isinstance(row, dict)
        and type(row.get("t")) is int
        and row["t"] >= 0
        and all(
            type(row.get(k)) in (int, float) and 0 <= row[k] <= rating
            for k in ("pv_w", "available_w", "readback_w")
        )
        and row["pv_w"] <= row["available_w"]
        and row.get("bms_connected", True) is True
    )


def _measure(rows: list[Row], i: int, rating: int) -> Row:
    """Observe a command until it settles, is superseded or loses evidence."""
    start = rows[i]
    cmd = start["command_w"]
    result = dict(t=start.get("t"), command_w=cmd)

    def finish(status: str) -> Row:
        return dict(result, status=status)

    if (
        not _valid(start, rating)
        or type(cmd) not in (float, int)
        or not 0 <= cmd <= rating
    ):
        return finish("invalid")
    if start.get("result") != "ack":
        return finish("no-ack")
    if cmd == start["readback_w"]:
        return finish("renewal")
    base = start["pv_w"]
    if cmd > start["available_w"]:
        return finish("solar-limited")
    if abs(cmd - base) <= TOLERANCE:
        return finish("small-step")
    sign = 1 if cmd > base else -1
    result["direction"] = "up" if sign == 1 else "down"
    if (
        i == 0
        or not _valid(rows[i - 1], rating)
        or rows[i - 1]["t"] + 1 != start["t"]
        or rows[i - 1]["available_w"] != start["available_w"]
        or abs(rows[i - 1]["pv_w"] - base) > TOLERANCE
        or abs(min(start["available_w"], start["readback_w"]) - base) > TOLERANCE
    ):
        return finish("moving-baseline")
    slopes: list[float] = []

    def fit() -> Row:
        # Exclude the first and last intervals. They can contain a partial
        # second of movement even for a constant slew rate.
        if not slopes or min(slopes) <= TOLERANCE:
            return {}
        rate = median(slopes)
        if max(abs(w - rate) for w in slopes) > max(TOLERANCE, 0.1 * rate):
            return {}
        first = result["first_motion_s"]
        moved = abs(rows[i + first]["pv_w"] - base)
        if moved > rate + max(TOLERANCE, 0.1 * rate):
            return {}
        return dict(
            w_per_s=rate,
            pct_per_s=round(100 * rate / rating, 4),
            slope_samples=len(slopes),
            delay_s=round(max(0, first - min(1, moved / rate)), 3),
        )

    previous = base
    stable = 0
    last_change = 0
    for j in range(i + 1, len(rows)):
        row = rows[j]
        age = j - i
        if not _valid(row, rating) or row["t"] != start["t"] + age:
            return finish("missing-sample")
        if row["available_w"] != start["available_w"]:
            return finish("sun-changed")
        if row["readback_w"] == cmd:
            result.setdefault("readback_s", age)
        elif "readback_s" in result or row["readback_w"] != start["readback_w"]:
            return finish("limit-changed")
        pv = row["pv_w"]
        progress = sign * (pv - base)
        if sign * (pv - previous) < -TOLERANCE or sign * (pv - cmd) > TOLERANCE:
            return finish("unexpected-motion")
        if abs(pv - previous) > TOLERANCE:
            last_change = age
        if progress > TOLERANCE:
            result.setdefault("first_motion_s", age)
        if abs(pv - cmd) <= TOLERANCE:
            stable += 1
        else:
            stable = 0
            # The final increment may be clipped by the target. The first
            # one may include a fractional delay. Only use interior slopes.
            if "first_motion_s" in result and age > result["first_motion_s"]:
                slopes.append(sign * (pv - previous))
        if stable >= 2 and "readback_s" in result:
            result["settled_s"] = age - stable + 1
            result.update(fit())
            return finish("settled")
        if age >= TIMEOUT and "readback_s" not in result:
            return finish("unconfirmed")
        if (
            "readback_s" in result
            and age - max(result["readback_s"], last_change) >= TIMEOUT
            and not stable
        ):
            return finish("stalled" if last_change else "no-response")
        if row.get("command_w") not in (None, cmd):
            # A fresh command censors settling. Preserve only a provisional
            # estimate, never mix it into the completed step statistics.
            if "readback_s" in result and (partial := fit()):
                result["provisional"] = partial
            return finish("superseded")
        previous = pv
    return finish("incomplete")


def identify(rows: list[Row], rating: int = 30000) -> Row:
    if type(rating) is not int or rating <= 0:
        raise ValueError("Expected positive rating in W")
    legs = [
        _measure(rows, i, rating)
        for i, row in enumerate(rows)
        if isinstance(row, dict) and row.get("command_w") is not None
    ]
    directions = {}
    for direction in ("down", "up"):
        complete = [
            r
            for r in legs
            if r.get("direction") == direction and r["status"] == "settled"
        ]
        fits = [r for r in complete if "w_per_s" in r]
        info = directions[direction] = dict(
            settled=len(complete), fitted=len(fits), confidence="insufficient"
        )
        if complete:
            info["median_settled_s"] = median(r["settled_s"] for r in complete)
        if fits:
            rate = median(r["w_per_s"] for r in fits)
            delay = median(r["delay_s"] for r in fits)
            consistent = all(
                abs(r["w_per_s"] - rate) <= rate * 0.1
                and abs(r["delay_s"] - delay) <= 1
                for r in fits
            )
            if not consistent:
                info["confidence"] = "mixed"
                continue
            info.update(
                w_per_s=rate,
                pct_per_s=round(rate * 100 / rating, 4),
                delay_s=delay,
                confidence="repeated" if len(fits) >= 3 else "limited",
            )
    return dict(
        directions=directions,
        counts=dict(Counter(r["status"] for r in legs)),
        steps=legs,
    )


def calibration_trace(
    rate: float = 5,
    delay: float = 2,
    readback: int = 1,
    targets: Sequence[int] = (3000, 12000),
    stuck: bool = False,
) -> list[Row]:
    """Generate independent steps for offline verification with the hidden plant."""
    from simulate_venus_ess import SimulatedInverter

    plant = SimulatedInverter(
        30000,
        30000,
        12000,
        rate,
        retained_limit=True,
        readback_delay=readback,
        response_delay=delay,
    )
    rows = []
    for tick in range(100 * len(targets)):
        cmd = targets[tick // 100] if tick % 100 == 1 else None
        rows.append(
            dict(
                t=tick,
                readback_w=plant.observe(tick),
                pv_w=plant.power,
                available_w=12000,
                result="ack" if cmd is not None else "none",
                command_w=cmd,
            )
        )
        if stuck:
            plant.dispatch(tick, cmd)
        else:
            plant.advance(tick, cmd)
    return rows


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--report",
        type=Path,
        help="Private controller JSON with --scenario and --trace",
    )
    source.add_argument(
        "--calibrate", action="store_true", help="Exercise the in-memory model only"
    )
    args = parser.parse_args()
    if args.calibrate:
        summary = {}
        for rate in (0.5, 1, 2, 5):
            rows = calibration_trace(rate=rate, targets=(3000, 12000) * 3)
            summary[str(rate)] = identify(rows)["directions"]
        summary["frozen_ac"] = identify(calibration_trace(targets=(3000,), stuck=True))[
            "counts"
        ]
    else:
        report = json.loads(args.report.read_text())
        if not report.get("scenario") or not report.get("trace"):
            parser.error("Expected a dynamic controller report with --trace")
        summary = identify(report["trace"])
    print(json.dumps(summary, allow_nan=False, indent=2))
