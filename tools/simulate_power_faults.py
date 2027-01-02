"""Offline failures of a GX, its link, inverter and AC-Out power balance."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulate_ac_coupling import Case, simulate  # noqa: E402
from simulate_venus_ess import (  # noqa: E402
    DEVICE_TIMERS,
    ESS_TIMEOUT,
    SimulatedInverter,
    Supervisor,
)
from simulate_victron_shadow import VictronShadow, gx_sample  # noqa: E402

RATING = 30000
REQUEST = 9000
LINK_FAULTS = ("cerbo-power-loss", "ethernet-loss", "inverter-reboot")
SITE_FAULTS = ("bms-loss", "charge-stop", "heat-pump-stop", "generator")


def link_fault(
    kind: str, ttl: int = 10, retained: bool = False, cutoff: int = 20
) -> Row:
    """One ESS request at t=0. Power loss also removes the GX watchdog."""
    if (
        kind not in LINK_FAULTS
        or type(cutoff) is not int
        or not 0 <= cutoff < ESS_TIMEOUT
    ):
        raise ValueError("Invalid link scenario or cutoff")
    sup = Supervisor("synthetic", RATING, RATING, 3, ttl)
    inv = SimulatedInverter(
        RATING, RATING, 14000, 0.5, device_ttl=ttl, retained_limit=retained
    )
    commands = []
    fallback = confirmed = at_deadline = None
    # Ethernet returns after the deadline. An inverter reboot lasts five seconds.
    resume = {
        "cerbo-power-loss": None,
        "ethernet-loss": 75,
        "inverter-reboot": cutoff + 6,
    }[kind]
    for t in range(181):
        if kind == "inverter-reboot" and t == cutoff + 1 and not retained:
            inv = SimulatedInverter(RATING, RATING, 14000, 0.5, device_ttl=ttl)
        visible = inv.observe(t)
        offline = t > cutoff and (resume is None or t < resume)
        command = None
        if not (offline and kind == "cerbo-power-loss"):
            plan = sup.tick(
                t,
                REQUEST if t == 0 else None,
                None if offline else visible,
                "offline" if offline else None,
            )
            command = plan.command_watts
            if command is not None:
                commands.append((t, command))
            if t and not offline and visible == RATING and confirmed is None:
                confirmed = t
        inv.advance(t, command)
        if t and inv.limit == RATING and fallback is None:
            fallback = t
        if t == ESS_TIMEOUT:
            at_deadline = inv.limit
    return dict(
        fault=kind,
        device_ttl_s=ttl,
        retained=retained,
        last_online_s=cutoff,
        reconnected_s=resume,
        commands=commands,
        limit_at_60s_w=at_deadline,
        returned_by_60s=at_deadline == RATING,
        model_return_s=fallback,
        first_observed_return_s=confirmed,
        final_limit_w=inv.limit,
    )


def sweep() -> list[Row]:
    rows = []
    for ttl in DEVICE_TIMERS:
        for retained in (False, True):
            results = [
                link_fault("cerbo-power-loss", ttl, retained, t)
                for t in range(ESS_TIMEOUT)
            ]
            rows.append(
                dict(
                    timer_s=ttl,
                    retained=retained,
                    cases=len(results),
                    returned_by_60s=sum(r["returned_by_60s"] for r in results),
                )
            )
    return rows


def site_fault(kind: str, gradient: float = 0.5, delay: int = 2) -> Row:
    if kind not in SITE_FAULTS:
        raise ValueError("Unknown site fault")
    # 14 kW PV on AC-Out. A 6 kW balanced pump is included only in its test.
    full = kind == "heat-pump-stop"
    base_load = 8000 if full else 3000
    model = VictronShadow()

    def point(t: int, fail: bool) -> Row:
        load = base_load + (6000 if full and not fail else 0)
        gen = fail and kind == "generator"
        gx = gx_sample(
            Source=2 if gen else 240,
            ActiveInput=0 if gen else 240,
            Soc=100 if full else 89,
            ChargeCurrentLimit=0 if full or (fail and kind == "charge-stop") else 320,
            BatteryConnected=int(not (fail and kind == "bms-loss")),
        )
        # Hold the measured PV fixed for the instantaneous before/after comparison.
        for i in (1, 2, 3):
            gx[f"L{i}/OutputPower"] = (load - 14000) / 3
            gx[f"L{i}/InputPower"] = (load - 14000) / 3 if gen else None
        if full:
            gx.update({"Mppt1/Current": 0, "Mppt2/Current": 0, "BatteryPower": 0})
        model.observe(
            t, {"/Ac/Power": 14000, "/Ac/MaxPower": RATING}, None, {"State": "offline"}
        )
        return model.evaluate(t, (t, gx), 1)

    point(100, False)
    before = point(102, False)
    after = point(104, True)
    result = dict(
        fault=kind,
        before_limit_w=before["Limit"],
        state=after["State"],
        limit_w=after["Limit"],
        reason=after["Reason"],
        charge_budget_w=after["ChargeBudget"],
        backfeed_w=after["Backfeed"],
    )
    if kind in ("heat-pump-stop", "charge-stop"):
        # Independent idealized response to the post-event target, with zero
        # charge acceptance and no DC generation in this AC-only energy study.
        ac = simulate(
            Case(
                mode="remote",
                loads_w=(base_load / 3,) * 3,
                gradient=gradient,
                delay_s=delay,
            )
        )
        for key in ("peak_unabsorbed_w", "unabsorbed_wh", "unabsorbed_s"):
            result[key] = round(ac[key], 3)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS, default=10)
    parser.add_argument("--retained-limit", action="store_true")
    parser.add_argument(
        "--cutoff", type=int, default=20, choices=range(60), metavar="0..59"
    )
    parser.add_argument("--gradient", type=float, choices=(0.5, 5.0), default=0.5)
    parser.add_argument("--sweep", action="store_true")
    args = parser.parse_args()
    results = dict(
        link=[
            link_fault(f, args.device_ttl, args.retained_limit, args.cutoff)
            for f in LINK_FAULTS
        ],
        site=[site_fault(f, args.gradient) for f in SITE_FAULTS],
    )
    if args.sweep:
        results["power_loss"] = sweep()
    print(json.dumps(results, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
