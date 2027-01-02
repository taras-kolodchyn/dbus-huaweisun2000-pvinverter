"""Match meter exports to nearby recorded GX observations. No device I/O."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence
    from simulation_types import Row, ShadowSample, Windows

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay_victron_shadow import inputs, number  # noqa: E402
from shadow_daily import overlaps_trial, trial_windows  # noqa: E402
from dbus_huaweisun2000_pvinverter.shadow_targets import (  # noqa: E402
    charge_budget as _charge_budget,
)
from dbus_huaweisun2000_pvinverter.power_shadow import MAX_SKEW  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_shadow import (  # noqa: E402
    GX_MAX_AGE,
)

# Diagnostic thresholds for this capture, not control limits.
ALIGN_S = 1
CHANGE_W = 200
MAX_PAIR_INTERVAL = 12


def observation(sample: ShadowSample) -> Row | None:
    _, pv, pair, gx_time, gx, position = sample
    incoming = [gx[f"L{i}/InputPower"] for i in range(1, 4)]
    outgoing = [gx[f"L{i}/OutputPower"] for i in range(1, 4)]
    battery = gx["BatteryPower"]
    if (
        gx["Source"] != 1
        or gx["ActiveInput"] != 1
        or position not in (1, 2)
        or gx["AcInput2"] != 1
        or gx["VebusConnected"] != 1
        or gx["Phases"] != 3
        or gx["BatteryConnected"] != 1
        or not all(map(number, incoming + outgoing + [battery]))
        or _charge_budget(gx) is None
    ):
        return None
    grid = pair["GridPower"]
    power = pv["/Ac/Power"]
    stamp = pair["LastUpdateTimestamp"]
    return dict(
        meter=stamp,
        gx=gx_time,
        skew_s=abs(gx_time - stamp),
        position=position,
        pv_start=pair.get("PvStartTimestamp"),
        grid_w=grid,
        pv_w=power,
        excess_w=max(0, -grid - power),
        battery_w=battery,
        mppt_w=gx["MpptPower"],
        quattro_input_w=sum(incoming),
        loads_w=sum(outgoing) + (power if position == 1 else 0),
        residual_w=grid - sum(incoming) + (power if position == 2 else 0),
        phase_grid_w=[pair[f"L{i}/GridPower"] for i in range(1, 4)],
        dess_active=gx["DynamicEssActive"],
    )


def alignment(row: Row) -> tuple[bool, int]:
    # Prefer a complete three-way match before comparing meter/GX distances.
    skewed = row["pv_start"] is not None and abs(row["pv_start"] - row["gx"]) > MAX_SKEW
    return skewed, row["skew_s"]


def matched(
    lines: Iterable[str], windows: Windows, rejected: Counter[str]
) -> Iterator[Row]:
    """One closest valid GX per distinct meter timestamp within one segment."""
    last = None
    last_meter = None
    segment = 0
    groups: dict[float, Row] = {}
    for index, line in enumerate(lines, 1):
        try:
            rec = json.loads(line)
            now = rec["timestamp"]
            if (
                type(rec["version"]) is not int
                or rec["version"] != 1
                or not number(now)
                or now <= 0
                or (last is not None and now <= last)
            ):
                raise ValueError("Expected increasing version 1 samples")
            sample = inputs(rec)
            s = rec.get("shadow", {})
            if last is not None and (
                now - last > 5 or any(last < lo <= now for lo, _ in windows)
            ):
                segment += 1
            last = now
            candidate = _candidate(sample, s, windows, now)
            if candidate is None:
                segment += 1
                continue
            stamp, row = candidate
            row["segment"] = segment
            if last_meter is not None and stamp < last_meter:
                rejected["meter-regression"] += 1
                segment += 1
                continue
            last_meter = stamp
            _prefer_closest(groups, stamp, row)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as e:
            raise ValueError(f"Invalid capture at line {index}: {e}") from e
    if last is None:
        raise ValueError("Empty capture")
    yield from _continuous_pairs(groups, rejected)


def _candidate(
    sample: ShadowSample | None, s: Row, windows: Windows, now: float
) -> tuple[float, Row] | None:
    if not sample or s["Victron/State"] != "grid":
        return None
    stamp = sample[2].get("LastUpdateTimestamp")
    if not number(stamp) or overlaps_trial(windows, now, sample):
        return None
    row = observation(sample)
    if row is None or not 0 <= now - row["gx"] <= GX_MAX_AGE:
        return None
    return stamp, row


def _prefer_closest(groups: dict[float, Row], stamp: float, row: Row) -> None:
    prev = groups.get(stamp)
    if prev is None:
        groups[stamp] = row
    elif any(
        prev[k] != row[k]
        for k in (
            "segment",
            "position",
            "pv_start",
            "pv_w",
            "grid_w",
            "phase_grid_w",
        )
    ):
        prev["conflict"] = True
    elif not prev.get("conflict") and alignment(row) < alignment(prev):
        groups[stamp] = row


def _continuous_pairs(
    groups: dict[float, Row], rejected: Counter[str]
) -> Iterator[Row]:
    previous = None
    last_start = None
    for row in groups.values():
        reason = None
        if row.get("conflict"):
            reason = "pair-conflict"
        elif alignment(row)[0]:
            reason = "source-skew"
        elif row["skew_s"] > ALIGN_S:
            reason = "gx-skew"
        elif (
            last_start is not None
            and row["pv_start"] is not None
            and row["pv_start"] <= last_start
        ):
            reason = "pv-not-advanced"
        if reason:
            rejected[reason] += 1
            previous = None
            continue
        last_start = row["pv_start"]
        row["continuous"] = bool(
            previous
            and previous["position"] == row["position"]
            and previous["segment"] == row["segment"]
            and 0 < row["meter"] - previous["meter"] <= MAX_PAIR_INTERVAL
            and row["gx"] > previous["gx"]
        )
        yield row
        previous = row


def signals(row: Row, previous: Row | None, following: Row | None) -> Sequence[str]:
    tags = []
    if not row["excess_w"]:
        tags.append("pv-covers-export")
    if row["battery_w"] < 0:
        tags.append("battery-discharge")
    if row["mppt_w"] > 0:
        tags.append("mppt-active")
    if row["quattro_input_w"] < 0:
        tags.append("quattro-reverse")
    if row["residual_w"] < -CHANGE_W:
        tags.append("unexplained-residual")
    if previous and row["continuous"]:
        drop = previous["loads_w"] - row["loads_w"]
        row["load_drop_w"] = round(drop, 3)
        if drop >= CHANGE_W:
            tags.append("load-drop")
            if (
                following
                and following["continuous"]
                and row["battery_w"] < 0
                and following["battery_w"] - row["battery_w"] >= CHANGE_W
                and following["grid_w"] - row["grid_w"] >= CHANGE_W
            ):
                tags.append("delayed-response")
    return tags


def analyze(lines: Iterable[str], windows: Windows = ()) -> Row:
    rejected: Counter[str] = Counter()
    rows = list(matched(lines, windows, rejected))
    exports: list[Row] = []
    episodes = above_episodes = 0
    counts: Counter[str] = Counter()
    for i, row in enumerate(rows):
        if row["grid_w"] >= 0:
            continue
        prev = rows[i - 1] if i else None
        nxt = rows[i + 1] if i + 1 < len(rows) else None
        if not row["continuous"] or prev is None or prev["grid_w"] >= 0:
            episodes += 1
        if row["excess_w"] and (
            not row["continuous"] or prev is None or not prev["excess_w"]
        ):
            above_episodes += 1
        tags = signals(row, prev, nxt)
        row.pop("segment")
        exports.append(
            dict(
                row,
                episode=episodes,
                signals=tags,
                above_episode=above_episodes if row["excess_w"] else None,
            )
        )
        if row["excess_w"]:
            counts.update(tags)
    above = [r for r in exports if r["excess_w"]]
    return dict(
        meter_updates=len(rows),
        export_updates=len(exports),
        episodes=episodes,
        above_huawei=len(above),
        above_episodes=above_episodes,
        above_change_threshold=sum(r["excess_w"] >= CHANGE_W for r in above),
        max_excess_without_reverse_w=max(
            (r["excess_w"] for r in above if r["quattro_input_w"] >= 0), default=None
        ),
        discharge_over_1kw_above=sum(r["battery_w"] < -1000 for r in above),
        signals_above=dict(counts),
        rejected=dict(rejected),
        max_skew_s=ALIGN_S,
        change_threshold_w=CHANGE_W,
        exports=exports,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    parser.add_argument("--trial-dir", type=Path)
    args = parser.parse_args()
    try:
        opener = gzip.open if args.capture.suffix == ".gz" else open
        with opener(args.capture, "rt", encoding="utf-8") as stream:
            report = analyze(stream, trial_windows(args.trial_dir))
        print(json.dumps(report, allow_nan=False, indent=2))
    except (ValueError, OSError, EOFError, zlib.error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
