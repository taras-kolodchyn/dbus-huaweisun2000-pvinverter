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

    issue = _step_issue(start, rating)
    if issue:
        return dict(result, status=issue)
    base = start["pv_w"]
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
        return dict(result, status="moving-baseline")
    motion = _Motion(start, rating, result, sign)
    for j in range(i + 1, len(rows)):
        row = rows[j]
        age = j - i
        issue = motion.observe(row, age)
        if issue:
            return dict(result, status=issue)
        if motion.stable >= 2 and "readback_s" in result:
            result["settled_s"] = age - motion.stable + 1
            result.update(motion.fit())
            return dict(result, status="settled")
        timeout = motion.timeout(age)
        if timeout:
            return dict(result, status=timeout)
        if row.get("command_w") not in (None, cmd):
            # A fresh command censors settling. Preserve only a provisional
            # estimate, never mix it into the completed step statistics.
            if "readback_s" in result and (partial := motion.fit()):
                result["provisional"] = partial
            return dict(result, status="superseded")
    return dict(result, status="incomplete")


class _Motion:
    """Track one acknowledged step until it settles or loses evidence."""

    def __init__(self, start: Row, rating: int, result: Row, sign: int) -> None:
        self.start = start
        self.rating = rating
        self.result = result
        self.sign = sign
        self.base: float = start["pv_w"]
        self.previous = self.base
        self.first_move: float = 0
        self.stable = 0
        self.last_change = 0
        self.slopes: list[float] = []

    def observe(self, row: Row, age: int) -> str | None:
        cmd = self.start["command_w"]
        if not _valid(row, self.rating) or row["t"] != self.start["t"] + age:
            return "missing-sample"
        if row["available_w"] != self.start["available_w"]:
            return "sun-changed"
        if row["readback_w"] == cmd:
            self.result.setdefault("readback_s", age)
        elif (
            "readback_s" in self.result or row["readback_w"] != self.start["readback_w"]
        ):
            return "limit-changed"
        pv = row["pv_w"]
        if (
            self.sign * (pv - self.previous) < -TOLERANCE
            or self.sign * (pv - cmd) > TOLERANCE
        ):
            return "unexpected-motion"
        self._record_power(pv, age)
        return None

    def _record_power(self, pv: float, age: int) -> None:
        progress = self.sign * (pv - self.base)
        if abs(pv - self.previous) > TOLERANCE:
            self.last_change = age
        if progress > TOLERANCE and "first_motion_s" not in self.result:
            self.result["first_motion_s"] = age
            self.first_move = abs(pv - self.base)
        if abs(pv - self.start["command_w"]) <= TOLERANCE:
            self.stable += 1
        else:
            self.stable = 0
            # The final increment may be clipped by the target. The first
            # one may include a fractional delay. Only use interior slopes.
            if "first_motion_s" in self.result and age > self.result["first_motion_s"]:
                self.slopes.append(self.sign * (pv - self.previous))
        self.previous = pv

    def timeout(self, age: int) -> str | None:
        if age >= TIMEOUT and "readback_s" not in self.result:
            return "unconfirmed"
        if (
            "readback_s" in self.result
            and age - max(self.result["readback_s"], self.last_change) >= TIMEOUT
            and not self.stable
        ):
            return "stalled" if self.last_change else "no-response"
        return None

    def fit(self) -> Row:
        # Exclude the first and last intervals. They can contain a partial
        # second of movement even for a constant slew rate.
        if not self.slopes or min(self.slopes) <= TOLERANCE:
            return {}
        rate = median(self.slopes)
        if max(abs(w - rate) for w in self.slopes) > max(TOLERANCE, 0.1 * rate):
            return {}
        first = self.result["first_motion_s"]
        moved = self.first_move
        if moved > rate + max(TOLERANCE, 0.1 * rate):
            return {}
        return dict(
            w_per_s=rate,
            pct_per_s=round(100 * rate / self.rating, 4),
            slope_samples=len(self.slopes),
            delay_s=round(max(0, first - min(1, moved / rate)), 3),
        )


def _step_issue(start: Row, rating: int) -> str | None:
    cmd = start["command_w"]
    if (
        not _valid(start, rating)
        or type(cmd) not in (float, int)
        or not 0 <= cmd <= rating
    ):
        return "invalid"
    if start.get("result") != "ack":
        return "no-ack"
    if cmd == start["readback_w"]:
        return "renewal"
    base = start["pv_w"]
    if cmd > start["available_w"]:
        return "solar-limited"
    if abs(cmd - base) <= TOLERANCE:
        return "small-step"
    return None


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
