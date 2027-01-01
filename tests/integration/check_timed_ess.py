"""Private hub4control, three Quattros and a loopback-only timed SUN2000."""

import argparse
from contextlib import closing
import json
import time

from check_venus_controller import BUILD, LOADS, VerifiedSite, controller
from ess_dongle import CASES, POLICIES, TimedDongle
from ess_site import Point
from ess_timed_site import INVENTORY_MS
from quattro_balance import PHASES, summarize
from simulate_dbus_power_limit import DIAG, LIMIT, power_limit_lab

DROP_S = 12
REBOUND_S = 28


class TimedSite(VerifiedSite):
    def __init__(self, mode, position):
        super().__init__(mode, position, LOADS, quattro=True)
        self.scenario = "timed"
        self.samples = []

    def profile_at(self, second):
        if DROP_S <= second < REBOUND_S:
            return Point((1000, 1000, 1000))
        if second >= REBOUND_S:
            return Point((4000, 5000, 6000))
        return Point(LOADS)

    def publish(self, model):
        self.publish_flows()
        self.samples.append(
            dict(
                t=model.second,
                power_w=model.session.physical_w,
                reported_w=model.pv["/Ac/Power"] if model.pv else None,
                readback_w=model.paths[LIMIT],
                grid_w=sum(self.frames[-1].grid),
                battery_w=self.frames[-1].battery,
                age_ms=model.paths[DIAG + "SampleAgeMs"],
                state=model.session.state,
            )
        )


def check(mode, position, policy, case, gradient, seconds, seed, trace=False):
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    site = TimedSite(mode, position)
    timing = TimedDongle(policy, case, seed, gradient, loopback=True, trace=trace)
    with (
        closing(timing),
        power_limit_lab(site=site, position=position, timing=timing) as (item, step),
    ):
        step()
        with controller(site.address) as proc:
            site.process = proc
            start = time.monotonic()
            for t in range(1, seconds + 1):
                time.sleep(max(0, start + t - time.monotonic()))
                if proc.poll() is not None or time.monotonic() - start - t >= 1:
                    raise RuntimeError("Lost real-time controller or missed tick")
                step()
            site.verify_sender()
            site.verify_feedback()
            assert item(DIAG + "Transport").GetValue(timeout=2) == "timed-loopback"
            assert site.status()["Ess/EnergyMeterInUse"] == 1
            assert site.phase_senders and all(site.bank.counts[p] for p in PHASES)
            assert len(site.frames) == len(site.samples) == seconds + 1
            assert all(abs(f.error) < 1e-6 for f in site.frames)
            assert all(
                s["readback_w"] is None
                for s in site.samples
                if s["state"] == "reconciling"
            )
            if case == "fixed":
                assert site.calls and timing.commands
                assert timing.epoch == 0 and not timing.stop_reason
            if case == "lost-ack":
                assert timing.epoch == 1
                if timing.recovery is None:
                    assert timing.state == "reconciling"
                else:
                    assert timing.recovery == "matched"
                assert all(
                    a[1] > b[1] for a, b in zip(timing.commands, timing.commands[1:])
                )
            drop = INVENTORY_MS + DROP_S * 1000
            cuts = (
                ms - drop
                for ms, watts in timing.commands
                if drop <= ms < INVENTORY_MS + REBOUND_S * 1000
            )
            result = dict(
                build=BUILD,
                mode=mode,
                position=position,
                policy=policy,
                case=case,
                gradient=gradient,
                seconds=seconds,
                seed=seed,
                calls=len(site.calls),
                rejected=sum(not r["accepted"] for r in site.requests),
                **timing.summary(),
                first_dispatch_after_drop_ms=next(cuts, None),
                flows=summarize(site.frames[1:]),
                peak_export_w=round(
                    max(0, *(-sum(f.grid) for f in site.frames[1:])), 2
                ),
            )
            if trace:
                result.update(
                    samples=site.samples, trace=timing.trace, requests=site.requests
                )
            return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=(1, 2), default=1)
    parser.add_argument("--position", type=int, choices=(1, 2), default=1)
    parser.add_argument("--policy", choices=POLICIES, default="adaptive")
    parser.add_argument("--case", choices=CASES, default="fixed")
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=5)
    parser.add_argument("--seconds", type=int, default=45)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    if not 15 <= args.seconds <= 300:
        parser.error("Use 15 to 300 seconds")
    print(json.dumps(check(**vars(args)), allow_nan=False))


if __name__ == "__main__":
    main()
