"""Offline AC-out load rejection study. Ideal real-power balance only."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import asdict, dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from simulation_types import Phases, Row

PV_RATING_W = 30000
PHASE_VA = 10000
INVERTER_W = 8000  # 25 C continuous output reference, not a trip threshold
CHARGER_A = 140
NOMINAL_WH = 48 * 1600
MODES = ("island", "remote", "frequency", "grid", "generator")
DERATING = ("none", "initial", "rated")
EPS = 1e-8


@dataclass(frozen=True)
class Case:
    # Before t=0 the balanced AC load consumes all PV. Change only the load.
    pv_w: float = 14000
    loads_w: tuple[float, float, float] = (0, 0, 0)
    seconds: float = 120
    mode: str = "island"
    soc_pct: float = 100
    dc_v: float = 48
    bms_a: float = 0
    vebus_a: float = 0
    mppt_w: float = 0
    gradient: float = 0.5
    delay_s: float = 2
    release_s: float | None = None
    rise_s: float = 1.5
    derating: str = "none"
    trip_delay_s: float | None = None

    def __post_init__(self) -> None:
        def check(name: str, value: float, low: float, high: float) -> None:
            if type(value) not in (int, float) or not low <= value <= high:
                raise ValueError(f"Invalid {name}, expected {low} to {high}")

        if self.mode not in MODES or self.derating not in DERATING:
            raise ValueError("Unknown topology or frequency response")
        check("PV watts", self.pv_w, 0, 14000)
        if not isinstance(self.loads_w, (list, tuple)) or len(self.loads_w) != 3:
            raise ValueError("Expected three phase loads")
        for load in self.loads_w:
            check("phase load", load, 0, 30000)
        check("seconds", self.seconds, 0.001, 3600)
        check("SOC", self.soc_pct, 0, 100)
        check("voltage", self.dc_v, 38, 66)
        check("BMS current", self.bms_a, 0, 2000)
        check("VE.Bus current", self.vebus_a, 0, 2000)
        check("MPPT watts", self.mppt_w, 0, 30000)
        check("gradient", self.gradient, 0.001, 100)
        check("delay", self.delay_s, 0, 3600)
        check("rise time", self.rise_s, 0.001, 3600)
        if self.release_s is not None:
            check("release", self.release_s, 0, 3600)
            if self.mode != "remote" or self.release_s <= self.delay_s:
                raise ValueError("Release must follow the remote response delay")
        if self.trip_delay_s is not None:
            check("trip delay", self.trip_delay_s, 0, 3600)
        if self.mode != "frequency" and (
            self.derating != "none" or self.trip_delay_s is not None
        ):
            raise ValueError("Trip and derating require frequency mode")

    @property
    def charge_limit_w(self) -> float:
        # MPPT and net VE.Bus charge share one BMS allowance.
        return min(self.dc_v * self.bms_a, self.mppt_w + self.dc_v * self.vebus_a)


def profile(c: Case) -> Iterator[tuple[float, float]]:
    """Event knots, including both sides of a discontinuous disconnection."""
    p = c.pv_w
    knots = [(0.0, p)]
    if c.mode == "remote":
        _remote_knots(c, p, knots)
    elif c.mode == "frequency":
        # A prescribed 50 to 51.50 Hz sweep, not a Quattro control law.
        # Test two possible bases for the 48% endpoint independently.
        start = c.rise_s * 0.20 / 1.50
        if c.derating == "initial":
            knots.append((start, p))
            p *= 0.48
        elif c.derating == "rated":
            # 48% of 30 kW exceeds the entire 0..14 kW study range.
            p = min(p, PV_RATING_W * 0.48)
        knots.append((c.rise_s, p))
        if c.trip_delay_s is not None:
            trip = c.rise_s + c.trip_delay_s
            knots.extend([(trip, p), (trip, 0.0)])
    knots.append((max(c.seconds, knots[-1][0]), knots[-1][1]))
    # Roundoff in e.g. 0.2 + 0.1 must not push a trip past the horizon.
    knots = [(c.seconds if abs(t - c.seconds) < 1e-12 else t, w) for t, w in knots]
    yield knots[0]
    for (t0, p0), (t1, p1) in pairwise(knots):
        if t1 > c.seconds:
            if t0 < c.seconds:
                yield c.seconds, p0 + (p1 - p0) * (c.seconds - t0) / (t1 - t0)
            break
        if (t0, p0) != (t1, p1):
            yield t1, p1


def _remote_knots(c: Case, p: float, knots: list[tuple[float, float]]) -> None:
    slope = PV_RATING_W * c.gradient / 100
    target = min(p, sum(c.loads_w))
    stop = c.delay_s + (p - target) / slope
    knots.append((c.delay_s, p))
    if c.release_s is None:
        knots.append((stop, target))
    else:
        low = max(target, p - slope * (c.release_s - c.delay_s))
        knots.extend(
            [
                (min(stop, c.release_s), low),
                (c.release_s, low),
                (c.release_s + (p - low) / slope, p),
            ]
        )


def balance(c: Case, pv: float) -> tuple[Phases, float, float, float]:
    """Positive phase watts flow from PV towards Quattro or an AC input."""
    phases = tuple(pv / 3 - load for load in c.loads_w)
    incoming = sum(max(v, 0) for v in phases)
    if c.mode in ("grid", "generator"):
        # No AC charging or phase compensation assumed on a stiff AC input.
        # Report gross backfeed separately, even for a net importing site.
        return phases, c.mppt_w, 0.0, 0.0
    rectified = sum(min(max(v, 0), CHARGER_A * c.dc_v) for v in phases)
    support = sum(min(max(-v, 0), INVERTER_W) for v in phases)
    above = sum(max(-v - INVERTER_W, 0) for v in phases)
    return phases, c.mppt_w + rectified - support, incoming - rectified, above


def knots(c: Case) -> Iterator[tuple[float, float]]:
    """Split at every change of slope before integrating with trapezoids."""
    # Per-phase inverter reference, change of direction and charger rating.
    bends = sorted(
        {
            3 * (load + offset)
            for load in c.loads_w
            for offset in (-INVERTER_W, 0, CHARGER_A * c.dc_v)
        }
    )
    points = list(profile(c))
    yield points[0]
    for (t0, p0), (t1, p1) in pairwise(points):
        if t0 != t1 and p0 != p1:
            cuts = {0.0, 1.0}
            for p in bends:
                u = (p - p0) / (p1 - p0)
                if 0 < u < 1:
                    cuts.add(u)
            # On each resulting interval the signed DC flow is linear too.
            for left, right in pairwise(sorted(cuts)):
                a = balance(c, p0 + left * (p1 - p0))[1]
                b = balance(c, p0 + right * (p1 - p0))[1]
                for level in (0, c.charge_limit_w):
                    if min(a, b) < level < max(a, b):
                        cuts.add(left + (right - left) * (level - a) / (b - a))
            for u in sorted(cuts):
                if EPS < u < 1 - EPS:
                    yield t0 + u * (t1 - t0), p0 + u * (p1 - p0)
        yield t1, p1


def sample(c: Case, t: float, pv: float, full: bool) -> Row:
    phases, dc, unrouted, above = balance(c, pv)
    charge = 0 if full else min(max(dc, 0), c.charge_limit_w)
    external = c.mode in ("grid", "generator")
    excess = unrouted + max(0, dc - charge)
    return dict(
        second=t,
        pv_w=pv,
        l1_w=phases[0],
        l2_w=phases[1],
        l3_w=phases[2],
        charge_w=charge,
        discharge_required_w=max(-dc, 0),
        unabsorbed_w=excess if excess > EPS else 0.0,
        above_continuous_w=above,
        ac_input_w=-sum(phases) if external else 0,
        backfeed_w=sum(max(v, 0) for v in phases) if external else 0,
    )


def samples(c: Case) -> Iterator[Row]:
    # Count only unused energy at the event. Do not assume that discharge
    # immediately restores permission to charge a previously full battery.
    room = NOMINAL_WH * 3600 * (100 - c.soc_pct) / 100
    it = iter(knots(c))
    last = sample(c, *next(it), room <= 0)
    yield last
    for t, pv in it:
        row = sample(c, t, pv, room <= 0)
        dt = t - last["second"]
        a, b = last["charge_w"], row["charge_w"]
        energy = (a + b) * dt / 2
        if room > 0 and energy >= room:
            # Solve area = a*x + 0.5*slope*x*x without cancellation.
            slope = (b - a) / dt
            x = min(dt, 2 * room / (a + math.sqrt(max(0, a * a + 2 * slope * room))))
            at = last["second"] + x
            power = last["pv_w"] + (pv - last["pv_w"]) * x / dt
            yield sample(c, at, power, False)
            room = 0
            last = sample(c, at, power, True)
            yield last
            if at >= t:
                continue
            row = sample(c, t, pv, True)
        else:
            room -= energy
        yield row
        last = row


def simulate(case: Case) -> Row:
    points = list(samples(case))

    def integrate(key: str) -> float:
        return (
            math.fsum(
                (a[key] + b[key]) * 0.5 * (b["second"] - a["second"])
                for a, b in pairwise(points)
            )
            / 3600
        )

    duration = math.fsum(
        b["second"] - a["second"]
        for a, b in pairwise(points)
        if max(a["unabsorbed_w"], b["unabsorbed_w"]) > 0
    )
    warnings = []
    if duration > 0:
        warnings.append("unabsorbed-power")
    if points[-1]["unabsorbed_w"] > 0:
        warnings.append("unresolved-at-horizon")
    if any(p["above_continuous_w"] > EPS for p in points):
        warnings.append("phase-above-continuous-reference")
    if case.mode == "generator" and any(p["backfeed_w"] > EPS for p in points):
        warnings.append("generator-backfeed")
    return dict(
        model="Ideal power balance only. Voltage and protection are unmodeled.",
        warnings=warnings,
        ratings=dict(
            pv_w=PV_RATING_W,
            quattro_va_per_phase=PHASE_VA,
            inverter_w_per_phase=INVERTER_W,
            charger_a_per_phase=CHARGER_A,
            battery_nominal_wh=NOMINAL_WH,
        ),
        case=asdict(case),
        peak_unabsorbed_w=max(p["unabsorbed_w"] for p in points),
        unabsorbed_wh=integrate("unabsorbed_w"),
        unabsorbed_s=duration,
        end_unabsorbed_w=points[-1]["unabsorbed_w"],
        battery_charge_wh=integrate("charge_w"),
        peak_discharge_required_w=max(p["discharge_required_w"] for p in points),
        peak_above_continuous_w=max(p["above_continuous_w"] for p in points),
        peak_abs_phase_w=[
            max(abs(p[key]) for p in points) for key in ("l1_w", "l2_w", "l3_w")
        ],
        peak_backfeed_w=max(p["backfeed_w"] for p in points),
        backfeed_wh=integrate("backfeed_w"),
        points=points,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument(
        "--pv-w",
        type=float,
        help="Balanced Huawei output before load loss, 0 to 14000 W",
    )
    loads = parser.add_mutually_exclusive_group()
    loads.add_argument(
        "--load-w",
        type=float,
        help="Total remaining balanced load in watts (default 0)",
    )
    loads.add_argument("--loads-w", type=float, nargs=3, metavar=("L1", "L2", "L3"))
    for name in ("seconds", "soc-pct", "dc-v", "bms-a", "vebus-a", "mppt-w"):
        parser.add_argument("--" + name, type=float)
    parser.add_argument(
        "--gradient", type=float, help="Remote slope in %% of 30 kW per second"
    )
    parser.add_argument(
        "--delay-s", type=float, help="Illustrative remote response delay"
    )
    parser.add_argument(
        "--release-s",
        type=float,
        help="Assume remote cap ends at this time after load loss",
    )
    parser.add_argument("--rise-s", type=float, help="Assumed time from 50 to 51.50 Hz")
    parser.add_argument("--derating", choices=DERATING)
    parser.add_argument(
        "--trip-delay-s",
        type=float,
        help="Assume disconnect this long after reaching 51.50 Hz",
    )
    parser.add_argument(
        "--csv",
        action="store_true",
        help="Write a piecewise linear trace instead of JSON",
    )
    options = {k: v for k, v in vars(parser.parse_args()).items() if v is not None}
    csv_output = options.pop("csv")
    if "load_w" in options:
        options["loads_w"] = (options.pop("load_w") / 3,) * 3
    for mode, keys in [
        ("remote", ("gradient", "delay_s", "release_s")),
        ("frequency", ("rise_s", "derating", "trip_delay_s")),
    ]:
        if options.get("mode") != mode and any(k in options for k in keys):
            parser.error(f"Those response parameters require --mode {mode}")
    try:
        result = simulate(Case(**options))
    except ValueError as exc:
        parser.error(str(exc))
    if csv_output:
        writer = csv.DictWriter(sys.stdout, fieldnames=list(result["points"][0]))
        writer.writeheader()
        writer.writerows(result["points"])
    else:
        print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
