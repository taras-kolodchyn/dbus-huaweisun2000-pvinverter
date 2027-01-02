"""Compare synthetic command leases. Never selects a device setting."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ess_watchdog import DEVICE_TIMERS, ESS_TIMEOUT  # noqa: E402
from simulate_ac_coupling import PV_RATING_W as RATING  # noqa: E402
from simulate_ac_emergency import Emergency, SOURCES, simulate  # noqa: E402


def cases(source: str, gradient: float, cut: int) -> Iterator[tuple[str, Emergency]]:
    # All cases run through expiry of the longest renewed lease. A short
    # interruption also probes handoff before/after an assumed expiry.
    base = Emergency(policy="source", source=source, gradient=gradient, seconds=180)
    yield "connected", base
    yield "cerbo-loss", replace(base, fault="cerbo", fault_at=cut)
    yield "link-recovery", replace(
        base, fault="dongle", fault_at=cut, restore_s=cut + 15
    )
    if source == "grid":
        yield "ess-silent", replace(base, fault="meter-stale", fault_at=cut)
    if source == "island":
        # A tight cap already in force can make the battery supply the house.
        yield "tight-cap", replace(
            base, initial_limit_w=1500, fault="cerbo", fault_at=cut
        )


def measure(name: str, case: Emergency) -> Row:
    r = simulate(case, trace=True)
    commands = r["commands"]
    grid = case.source == "grid"
    deadline = None
    physical = None
    if grid and name in ("cerbo-loss", "ess-silent"):
        deadline = case.fault_at - 1 + ESS_TIMEOUT
        physical = next(
            (
                row["t"]
                for row in r["trace"]
                if row["t"] >= case.fault_at and row["device_limit_w"] == RATING
            ),
            None,
        )
    late = deadline is not None and (physical is None or physical > deadline)
    risk = [
        w
        for w in r["warnings"]
        if w in ("expiry-without-grid", "release-without-grid", "ownership-conflict")
    ]
    if late:
        risk.append("grid-deadline-missed")
    # A fixed 14 kW resource and 1 kW per phase never require battery
    # discharge without curtailment. The surplus is reported independently.
    return dict(
        scenario=name,
        commands=len(commands),
        expiry_s=r["device_expired_s"],
        release_deadline_s=deadline,
        physical_release_s=physical,
        observed_release_s=r["first_release_observed_s"],
        final_limit_w=r["final_limit_w"],
        surplus_wh=round(r["unabsorbed"]["wh"], 4),
        generator_reverse_wh=round(r["generator_reverse"]["wh"], 4),
        grid_export_wh=round(r["grid_export"]["wh"], 4),
        extra_discharge_wh=round(r["battery_discharge_wh"], 4),
        unmet_wh=round(r["unmet"]["wh"], 4),
        risk=risk,
    )


def compare(gradient: float = 5, cut: int = 16) -> Row:
    if type(cut) is not int or not 6 <= cut <= 59:
        raise ValueError("Choose a loss time from 6 to 59 seconds")
    results = {}
    for source in SOURCES:
        rows: list[Row] = []
        for ttl in (*DEVICE_TIMERS, 0):
            for retained in ((False, True) if ttl else (False,)):
                tests = [
                    measure(name, replace(c, device_ttl=ttl, retained_limit=retained))
                    for name, c in cases(source, gradient, cut)
                ]
                rows.append(
                    dict(
                        timer_s=ttl,
                        behavior=(
                            "persistent"
                            if not ttl
                            else "retained" if retained else "expires"
                        ),
                        cases=tests,
                        commands=sum(t["commands"] for t in tests),
                        flagged_cases=sum(bool(t["risk"]) for t in tests),
                    )
                )
        # A timer can only make the shortlist if it passes both hypotheses.
        # Keep the energy trade-offs visible instead of minimizing traffic alone.
        candidates = []
        for ttl in (*DEVICE_TIMERS, 0):
            trials = [r for r in rows if r["timer_s"] == ttl]
            if any(r["flagged_cases"] for r in trials):
                continue
            candidates.append(
                dict(
                    timer_s=ttl,
                    worst_commands=max(r["commands"] for r in trials),
                    worst_extra_discharge_wh=max(
                        t["extra_discharge_wh"] for r in trials for t in r["cases"]
                    ),
                )
            )
        results[source] = dict(
            rows=rows,
            screened=sorted(candidates, key=lambda c: c["worst_commands"]),
            eligible_by_behavior={
                behavior: [
                    r["timer_s"]
                    for r in sorted(rows, key=lambda x: x["commands"])
                    if r["behavior"] == behavior and not r["flagged_cases"]
                ]
                for behavior in ("expires", "retained", "persistent")
            },
        )
    return dict(
        seconds_per_case=180,
        cut_s=cut,
        gradient_pct_s=gradient,
        model=(
            "Offline only. Hidden physical release and observed confirmation "
            "are distinct. No timer is verified."
        ),
        sources=results,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=5)
    parser.add_argument(
        "--cut", type=int, choices=range(6, 60), default=16, metavar="6..59"
    )
    args = parser.parse_args()
    print(json.dumps(compare(args.gradient, args.cut), indent=2, allow_nan=False))
