"""Reconstruct common one-second AC-Out inputs from local GX observations."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from energy_totals import Totals  # noqa: E402
from replay_victron_shadow import Strategy, inputs, number
from shadow_daily import overlaps_trial
from simulate_home_day import Config, DAY as DAY, PV_RATING_W as PV_RATING_W, profile
from dbus_huaweisun2000_pvinverter.power_shadow import MAX_AGE, MAX_SKEW

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Any
    from ess_site import Point as SitePoint
    from simulation_types import Phases, Row, ShadowSample, Windows

CHARGE_W = 14000
DISCHARGE_W = 16000
PEAK_W = 14000


@dataclass(frozen=True)
class GridReference:
    """One fully observed earlier meter poll and its aligned VE.Bus reading."""

    meter_time: float
    pv_start: float
    gx_time: float
    seen: float
    active_in: Phases
    upstream_w: float
    grid_w: float


@dataclass(frozen=True)
class Point:
    time: float
    loads: Phases
    pv: float
    mppt: float
    soc: float
    charge: float
    start: bool = False
    grid: bool = True
    position: int = 1
    outside: Phases = (0, 0, 0)
    target: int = 50
    measured_grid: float | None = None
    measured_battery: float | None = None
    pair_time: float | None = None
    bms_charge_w: float | None = None
    gx_time: float | None = None
    ac_flow: Phases | None = None
    dess_active: int | None = None
    hub_mode: int | None = None
    battery_life: int | None = None
    reference: GridReference | None = None


def synthetic(*, start_soc: float = 87) -> Iterator[Point]:
    config = Config(
        start_soc=start_soc,
        peak_w=PEAK_W,
        mppt_peak_w=4000,
        charge_w=CHARGE_W,
        discharge_w=DISCHARGE_W,
    )
    for t, x in enumerate(profile(config)):
        yield Point(
            t,
            x.loads,
            x.available_w,
            x.mppt_w,
            config.start_soc,
            CHARGE_W,
            start=t == 0,
            grid=x.grid,
        )


def _read_site(now: float, sample: ShadowSample, row: Row) -> Point | None:
    """Read both signed sides before deciding whether loads can be simulated."""
    pair_time, pv, pair, gx_time, gx, position = sample
    if (
        position not in (1, 2)
        or gx["ActiveInput"] != 1
        or pv["/Ac/MaxPower"] != PV_RATING_W
    ):
        return None
    incoming = [gx[f"L{i}/InputPower"] for i in (1, 2, 3)]
    outgoing = [gx[f"L{i}/OutputPower"] for i in (1, 2, 3)]
    if not all(number(w) and abs(w) <= PV_RATING_W for w in incoming + outgoing):
        return None
    generation = pv["/Ac/Power"]
    share = generation / 3
    loads = tuple(w + (share if position == 1 else 0) for w in outgoing)
    outside = tuple(
        pair[f"L{i}/GridPower"] - w + (share if position == 2 else 0)
        for i, w in enumerate(incoming, 1)
    )
    solar = row["MpptPower"]
    if (
        sum(loads) > PV_RATING_W
        or not 0 <= solar <= PV_RATING_W
        or max(map(abs, outside)) > PV_RATING_W
        or not 0 <= gx["GridSetpoint"] <= PV_RATING_W
    ):
        return None
    # ChargeBudget is the remaining VE.Bus allowance after DC solar.
    charge = min(
        CHARGE_W, gx["Voltage"] * gx["ChargeCurrentLimit"], solar + row["ChargeBudget"]
    )
    if gx["Soc"] == 100:
        charge = 0
    return Point(
        now,
        loads,
        generation,
        solar,
        gx["Soc"],
        charge,
        position=position,
        outside=outside,
        target=int(gx["GridSetpoint"]),
        measured_grid=pair["GridPower"],
        measured_battery=gx["BatteryPower"],
        pair_time=pair_time,
        gx_time=gx_time,
        ac_flow=tuple(a - b for a, b in zip(outgoing, incoming)),
        dess_active=gx.get("DynamicEssActive"),
        hub_mode=gx.get("Hub4Mode"),
        battery_life=gx.get("BatteryLifeState"),
        bms_charge_w=gx["Voltage"] * gx["ChargeCurrentLimit"],
    )


class GridHistory:
    """Keep the best aligned observation from the preceding distinct poll."""

    reference: GridReference | None
    context: tuple[object, ...] | None
    epoch: tuple[float, float] | None
    candidate: GridReference | None

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.context = self.epoch = self.candidate = self.reference = None

    def observe(self, point: Point, sample: ShadowSample) -> GridReference | None:
        start, _, pair, gx_time, gx, position = sample
        meter = pair["LastUpdateTimestamp"]
        context = (
            position,
            point.hub_mode,
            point.dess_active,
            point.battery_life,
            gx["GridSetpoint"],
            gx["Mppt1/Instance"],
            gx["Mppt2/Instance"],
        )
        epoch = start, meter
        if context != self.context:
            self.context = context
            self.epoch = self.candidate = self.reference = None
        if epoch != self.epoch:
            # Freeze on first sight of this poll. A later GX refresh cannot
            # turn a previously rejected reference into an eligible one.
            prev = self.candidate
            self.reference = None
            if (
                prev is not None
                and prev.seen < min(start, meter)
                and prev.gx_time < gx_time
                and 0 < start - prev.pv_start <= MAX_AGE
                and 0 < meter - prev.meter_time <= MAX_AGE
            ):
                self.reference = prev
            self.candidate = None
            self.epoch = epoch
        if max(start, meter, gx_time) - min(start, meter, gx_time) <= MAX_SKEW and (
            self.candidate is None
            or abs(gx_time - meter) < abs(self.candidate.gx_time - meter)
        ):
            incoming = tuple(gx[f"L{i}/InputPower"] for i in (1, 2, 3))
            # Use the signed total. The three phase readings can differ
            # slightly from the meter total due to independent rounding.
            assert point.measured_grid is not None
            upstream = (
                point.measured_grid - sum(incoming) + (point.pv if position == 2 else 0)
            )
            self.candidate = GridReference(
                meter,
                start,
                gx_time,
                point.time,
                incoming,
                upstream,
                point.measured_grid,
            )
        return self.reference


def reconstruct(
    now: float, sample: ShadowSample, row: Row, *, history: Any = None
) -> Point | None:
    """Record upstream observations separately from accepted load intervals."""
    p = _read_site(now, sample, row)
    if p is None:
        if history is not None:
            history.reset()
        return None
    reference = history.observe(p, sample) if history is not None else None
    # A signed phase output is valid telemetry for the upstream meter,
    # but the plant only accepts non-negative downstream loads.
    if min(p.loads) < -1e-6:
        return None
    return replace(p, loads=tuple(max(0, w) for w in p.loads), reference=reference)


@dataclass(frozen=True)
class _Reading:
    time: float
    point: Point | None
    status: str
    gap: bool
    trial_started: bool

    def exclusion_since(self, previous: _Reading) -> str | None:
        if self.gap:
            return "gap"
        if self.trial_started or "trial" in (self.status, previous.status):
            return "trial"
        if previous.point is None:
            return previous.status
        if self.point is None:
            return self.status
        if previous.point.position != self.point.position:
            return "topology"
        return None


class Capture:
    """Stream eligible, adjacent intervals without filling missing time."""

    excluded: Totals
    states: Counter[str]
    positions: Counter[int]
    observed: Totals
    pair: Row | None
    last: float | None
    first: float | None

    def __init__(self, lines: Iterable[str], windows: Windows = ()) -> None:
        self.lines = lines
        self.windows = windows
        self.first = self.last = None
        self.samples = self.segments = self.seconds = 0
        self.excluded = Totals()
        self.states = Counter()
        self.positions = Counter()
        self.observed = Totals()
        self.native = Strategy(None, 90)
        self.pair = None
        self.history = GridHistory()

    def decode(self, r: Row) -> tuple[Point | None, str]:
        now = r["timestamp"]
        if type(r["version"]) is not int or r["version"] != 1:
            raise ValueError("unknown version")
        if (
            not number(now)
            or not 0 < now < 253402300800
            or (self.last is not None and now <= self.last)
        ):
            raise ValueError("expected increasing capture timestamps")
        sample = inputs(r)
        if overlaps_trial(self.windows, now, sample):
            return None, "trial"
        if r.get("error"):
            return None, "bus-unavailable"
        state = r["shadow"]["Victron/State"]
        if state != "grid":
            self.history.reset()
            return None, state if isinstance(state, str) and state else "unavailable"
        if sample is None:
            return None, "unavailable"
        # GX can change between meter polls. A given paired Huawei
        # timestamp must still identify exactly one meter / PV observation.
        stamp, _, pair, *_ = sample
        if stamp == self.native.last_stamp and pair != self.pair:
            return None, "pair-conflict"
        self.pair = pair
        row = self.native.step(now, sample, 0)
        # A valid aligned warm-up poll can inform the next observation.
        # It never contributes an additional scored second.
        warming = (
            row["State"] == "recovering" and row.get("Reason") == "need-two-samples"
        )
        if row["State"] != "grid" and not warming:
            self.history.reset()
            return None, row["State"]
        p = reconstruct(now, sample, row, history=self.history)
        if warming:
            return None, "recovering"
        return (p, "grid") if p else (None, "invalid-site")

    def __iter__(self) -> Iterator[Point]:
        previous: _Reading | None = None
        held: Point | None = None
        cursor: float | None = None
        for n, line in enumerate(self.lines, 1):
            reading = self._decode_line(n, line)
            now = reading.time
            if self.first is None:
                self.first = now
            else:
                assert self.last is not None
                assert previous is not None
                excluded = reading.exclusion_since(previous)
                if excluded is not None:
                    if cursor is not None:
                        self.excluded["fractional"] += self.last - cursor
                    self.excluded[excluded] += now - self.last
                    cursor = held = None
                else:
                    if cursor is None:
                        cursor = self.last
                        first_tick = True
                    # Sample at the beginning of each whole second. A new GX
                    # reading within that second is only used on the next tick.
                    while cursor + 1 <= now:
                        current = held or previous.point
                        assert current is not None
                        yield self._observe_second(current, cursor, first_tick)
                        first_tick = False
                        cursor += 1
                        held = None
                    if cursor < now and held is None:
                        held = previous.point
            self.last = now
            previous = reading
        if not self.samples:
            raise ValueError("Empty capture")
        if cursor is not None:
            assert self.last is not None
            self.excluded["fractional"] += self.last - cursor

    def _observe_second(self, current: Point, cursor: float, first_tick: bool) -> Point:
        assert (
            current.measured_grid is not None and current.measured_battery is not None
        )
        self.seconds += 1
        self.segments += int(first_tick)
        self.positions[current.position] += 1
        self.observed.add(
            dict(
                pv=current.pv,
                mppt=current.mppt,
                loads=sum(current.loads),
                outside=sum(current.outside),
                grid_import=max(0, current.measured_grid),
                export=max(0, -current.measured_grid),
                charge=max(0, current.measured_battery),
                discharge=max(0, -current.measured_battery),
            )
        )
        return replace(current, time=cursor, start=first_tick)

    def _decode_line(self, n: int, line: str) -> _Reading:
        try:
            data = json.loads(line)
            now = data["timestamp"]
            gap = self.last is not None and number(now) and now - self.last > 5
            if gap:
                self.native.reset()
            trial_started = (
                self.last is not None
                and number(now)
                and any(self.last < lo <= now for lo, _ in self.windows)
            )
            if gap or trial_started:
                self.history.reset()
            point, status = self.decode(data)
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
        ) as e:
            raise ValueError(f"Invalid capture at line {n} ({e})") from e
        self.samples = n
        self.states[status] += 1
        if point is None and status != "recovering":
            self.native.reset()
            self.history.reset()
        return _Reading(now, point, status, gap, trial_started)

    def report(self) -> Row:
        assert self.last is not None and self.first is not None
        span = self.last - self.first
        return dict(
            source="shadow",
            samples=self.samples,
            span_s=span,
            start_utc=datetime.fromtimestamp(self.first, timezone.utc).isoformat(),
            end_utc=datetime.fromtimestamp(self.last, timezone.utc).isoformat(),
            short_of_day_s=max(0, DAY - span),
            compared_s=self.seconds,
            segments=self.segments,
            observed_wh={k: round(v / 3600, 5) for k, v in self.observed.items()}
            or None,
            position_seconds=dict(self.positions),
            states=dict(self.states),
            excluded_s=dict(self.excluded),
            trial_windows=len(self.windows),
        )


def replay_window(
    points: Iterable[Point], segment: int, offset: int, seconds: int
) -> list[Point]:
    """Select a contiguous grid window. Consume the full file to verify its trailer."""
    if segment < 1 or offset < 0 or seconds < 1:
        raise ValueError("Invalid replay window")
    current = index = 0
    selected: list[Point] = []
    for p in points:
        if p.start:
            current += 1
            index = 0
        if current == segment and offset <= index < offset + seconds:
            if not p.grid or (
                selected
                and (
                    p.position != selected[0].position
                    or p.target != selected[0].target
                    or abs(p.time - selected[-1].time - 1) > 1e-6
                )
            ):
                raise ValueError(
                    "Expected continuous grid with fixed topology and target"
                )
            selected.append(p)
        index += 1
    if len(selected) != seconds:
        raise ValueError("Selected segment is too short")
    return selected


def as_site_input(x: Point) -> SitePoint:
    from ess_site import Point as SitePoint
    from quattro_balance import DC_V

    return SitePoint(
        loads=x.loads,
        available=int(x.pv),
        ccl=min(CHARGE_W, x.charge) / DC_V,
        dcl=DISCHARGE_W / DC_V,
        mppt=x.mppt,
    )


Runs = list[list[Point]]
