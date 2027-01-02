"""Rank observed Shadow events and retain only complete private lab windows."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from house_profile import Point
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from house_profile import Capture, CHARGE_W  # noqa: E402
from quattro_balance import ETA  # noqa: E402
from shadow_daily import trial_windows  # noqa: E402

EVENTS = (
    "load_drop_w",
    "phase_spread_w",
    "pv_ramp_w_s",
    "combined_solar_w",
    "extra_discharge_w",
    "bms_derating_w",
)


def utc(time: float) -> str:
    return datetime.fromtimestamp(time, timezone.utc).isoformat()


def scores(p: Point, previous: Point | None) -> Row:
    """All scores are positive magnitudes. Never infer sun beyond measured PV."""
    result = {"phase_spread_w": max(p.loads) - min(p.loads)}
    if previous is not None:
        result["load_drop_w"] = sum(previous.loads) - sum(p.loads)
        if p.pair_time is not None and previous.pair_time is not None:
            elapsed = p.pair_time - previous.pair_time
            if elapsed > 0:
                result["pv_ramp_w_s"] = abs(p.pv - previous.pv) / elapsed
    if p.pv > 0 and p.mppt > 0:
        result["combined_solar_w"] = p.pv + p.mppt
    if p.measured_battery is not None:
        # Counterfactual AC-Out with zero grid exchange and full recorded solar.
        # Do not attribute scheduled dispatch or conversion losses to Huawei.
        need = max(0, (sum(p.loads) - p.pv) / ETA - p.mppt)
        result["extra_discharge_w"] = -p.measured_battery - need
    if p.bms_charge_w is not None:
        result["bms_derating_w"] = CHARGE_W - p.bms_charge_w
    return {k: v for k, v in result.items() if v > 1e-6}


@dataclass
class Window:
    segment: int
    offset: int
    points: list[Point]
    ticks: dict[str, int]

    def report(self) -> Row:
        return dict(
            segment=self.segment,
            offset=self.offset,
            seconds=len(self.points),
            start_utc=utc(self.points[0].time),
            start_soc=self.points[0].soc,
            position=self.points[0].position,
            event_ticks=self.ticks,
        )


def merge(winners: Iterable[Window]) -> list[Window]:
    """Overlaps share a controller run only within one continuous segment."""
    windows: list[Window] = []
    for w in sorted(winners, key=lambda w: (w.segment, w.offset)):
        last = windows[-1] if windows else None
        if (
            last
            and last.segment == w.segment
            and w.offset < last.offset + len(last.points)
        ):
            shift = w.offset - last.offset
            last.ticks.update({name: t + shift for name, t in w.ticks.items()})
            last.points.extend(w.points[len(last.points) - shift :])
        else:
            windows.append(w)
    return windows


def observation(name: str, score: float, p: Point, prev: Point | None) -> Row:
    row = dict(
        score=score,
        time_utc=utc(p.time),
        loads_w=p.loads,
        pv_w=p.pv,
        mppt_w=p.mppt,
        battery_w=p.measured_battery,
        bms_charge_w=p.bms_charge_w,
        effective_charge_w=p.charge,
    )
    if name == "pv_ramp_w_s":
        assert (
            prev is not None and p.pair_time is not None and prev.pair_time is not None
        )
        row.update(change_w=p.pv - prev.pv, elapsed_s=p.pair_time - prev.pair_time)
    elif name == "load_drop_w":
        assert prev is not None
        row["previous_load_w"] = sum(prev.loads)
    return row


def select(
    points: Iterable[Point],
    before: int = 60,
    after: int = 40,
    events: Sequence[str] = EVENTS,
) -> tuple[Row, list[Window]]:
    """Scan through EOF. Memory is bounded by the horizons, not the day length."""
    events = _validate_selection(events, before, after)
    history: deque[tuple[Point, Row]] = deque(maxlen=before + after)
    observed: dict[str, Row] = {}
    selected: dict[str, Row] = {}
    winners: dict[str, Window] = {}
    previous = None
    segment = offset = eligible = limited = 0
    duration = periods = longest = 0
    longest_start = None
    for p in points:
        if p.start or not segment:
            segment += 1
            offset = 0
        if (
            p.start
            or previous is None
            or not p.grid
            or not previous.grid
            or p.target != previous.target
            or p.position != previous.position
            or abs(p.time - previous.time - 1) > 1e-6
        ):
            duration = 0
            history.clear()
            previous = None
        if p.grid:
            values = scores(p, previous)
            if "bms_derating_w" in values:
                limited += 1
                periods += int(duration == 0)
                duration += 1
                if duration > longest:
                    longest = duration
                    longest_start = p.time - duration + 1
            else:
                duration = 0
            _observe_peaks(events, observed, values, p, previous)
            history.append((p, values))
            if len(history) == history.maxlen and 20 <= history[0][0].soc <= 100:
                eligible += 1
                _select_peaks(
                    events, history, before, segment, offset, selected, winners
                )
        previous = p
        offset += 1
    windows = merge(winners.values())
    categories = _categories(events, observed, selected)
    return (
        dict(
            before_s=before,
            after_s=after,
            eligible_windows=eligible,
            bms_limited_s=limited,
            bms_periods=periods,
            bms_longest_s=longest,
            bms_longest_start_utc=(
                utc(longest_start) if longest_start is not None else None
            ),
            events=categories,
            windows=[w.report() for w in windows],
            seconds_per_mode=sum(len(w.points) for w in windows),
        ),
        windows,
    )


def _validate_selection(
    events: Sequence[str], before: int, after: int
) -> tuple[str, ...]:
    if any(type(x) is not int or not 10 <= x <= 300 for x in (before, after)):
        raise ValueError("Expected 10 to 300 seconds on each side")
    if not events or set(events) - set(EVENTS):
        raise ValueError("Unknown or empty event selection")
    return tuple(dict.fromkeys(events))


def _observe_peaks(
    events: Sequence[str],
    observed: dict[str, Row],
    values: Row,
    p: Point,
    previous: Point | None,
) -> None:
    for name in events:
        if values.get(name, 0) > observed.get(name, {}).get("score", 0):
            observed[name] = observation(name, values[name], p, previous)


def _select_peaks(
    events: Sequence[str],
    history: deque[tuple[Point, Row]],
    before: int,
    segment: int,
    offset: int,
    selected: dict[str, Row],
    winners: dict[str, Window],
) -> None:
    event, ranks = history[before]
    for name in events:
        if ranks.get(name, 0) > selected.get(name, {}).get("score", 0):
            selected[name] = observation(
                name, ranks[name], event, history[before - 1][0]
            )
            winners[name] = Window(
                segment,
                offset + 1 - len(history),
                [x for x, _ in history],
                {name: before},
            )


def _categories(
    events: Sequence[str], observed: dict[str, Row], selected: dict[str, Row]
) -> dict[str, Row]:
    categories = {}
    for name in events:
        entry: Row = dict(observed=observed.get(name), selected=selected.get(name))
        if name not in observed:
            entry["status"] = "not-observed"
        elif name not in selected:
            entry["status"] = "insufficient-context"
        elif observed[name]["score"] > selected[name]["score"]:
            entry["status"] = "lower-replayable-peak"
        else:
            entry["status"] = "peak"
        categories[name] = entry
    return categories


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("capture", type=Path)
    parser.add_argument("--trial-dir", type=Path)
    parser.add_argument("--before", type=int, default=60)
    parser.add_argument("--after", type=int, default=40)
    parser.add_argument("--event", action="append", choices=EVENTS)


def scan(args: argparse.Namespace) -> tuple[Row, list[Window]]:
    opener = gzip.open if args.capture.suffix == ".gz" else open
    with opener(args.capture, "rt", encoding="utf-8") as stream:
        profile = Capture(stream, trial_windows(args.trial_dir))
        report, windows = select(profile, args.before, args.after, args.event or EVENTS)
        report["input"] = profile.report()
        report["input"]["trial_log_supplied"] = bool(args.trial_dir)
        return report, windows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    try:
        report, _ = scan(parser.parse_args())
        print(json.dumps(report, allow_nan=False, indent=2))
    except (ValueError, OSError, EOFError, zlib.error, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
