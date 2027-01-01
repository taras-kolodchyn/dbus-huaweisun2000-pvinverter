"""Real-time home replay using only a pinned private controller and loopback."""

import argparse
from dataclasses import replace
import gzip
import json
from pathlib import Path
import time
import zlib

from check_venus_controller import BUILD, HUB, VerifiedSite, controller
from house_profile import Capture, as_site_input, replay_window, synthetic
from house_twin import house_supply
from quattro_balance import CAPACITY_WS, DC_V, PHASES
from shadow_daily import trial_windows
from simulate_dbus_power_limit import DIAG, power_limit_lab
from simulate_grid_return import metrics


class HouseSite(VerifiedSite):
    def __init__(self, points, mode, floor, *, position=1, placement=False):
        first = points[0]
        super().__init__(mode, position, first.loads, quattro=True, soc=first.soc)
        self.placement = placement
        self.points = points
        self.scenario = "capture"
        self.setpoint = first.target
        self.soc_floor = floor
        self.initial = self.input = self.profile_at(0)
        self.rows = []
        self.process = None

    def profile_at(self, second):
        x = as_site_input(self.points[second])
        usable = max(0, self.bank.energy_ws - CAPACITY_WS * self.soc_floor / 100)
        return replace(x, dcl=min(x.dcl, usable / DC_V))

    def sample(self, second, power, available):
        soc = self.bank.soc
        f = super().sample(second, power, available)
        if self.placement:
            return replace(f, soc=soc)
        return house_supply(
            self.points[second],
            self.frames[-1],
            replace(f, soc=soc),
            self.bank.charge_limit,
        )

    def publish(self, model):
        super().publish(model)
        x = self.points[model.second]
        flow = self.frames[-1]
        pv = model.pv["/Ac/Power"]
        p = model.paths
        self.rows.append(
            dict(
                t=model.second,
                source="grid",
                time=x.time,
                grid_w=tuple(a + b for a, b in zip(flow.grid, x.outside)),
                loads=x.loads,
                pv_w=pv,
                available_w=self.input.available,
                mppt_w=flow.mppt,
                battery_w=flow.battery,
                soc=self.bank.soc,
                error_w=flow.error,
                command=p[DIAG + "CommandWatts"],
                observed=p[DIAG + "ReadbackWatts"],
                request=p[DIAG + "RequestWatts"],
                cap=p.get(DIAG + "RecoveryCapWatts"),
                evidence=p.get(DIAG + "Evidence"),
                state=p[DIAG + "State"],
                ownership=p.get(DIAG + "Ownership"),
                reserve=p.get(DIAG + "ReserveWatts"),
            )
        )


def check(points, mode, policy, gradient, floor, guard_owner=False, *, position=1):
    if not __debug__:
        raise RuntimeError("Lab assertions must be enabled")
    placement = policy == "placement"
    if position not in (1, 2) or (position == 2 and not placement):
        raise ValueError("Use the grid-only placement policy for AC-In 2")
    if placement and (
        not points
        or any(
            not x.grid
            or x.target != points[0].target
            or x.position != points[0].position
            or abs(x.time - points[0].time - i) > 1e-6
            or (i and x.start)
            for i, x in enumerate(points)
        )
    ):
        raise ValueError("Expected one uninterrupted grid window")
    guard_owner = guard_owner or placement
    site = HouseSite(points, mode, floor, position=position, placement=placement)
    with power_limit_lab(
        site=site,
        modbus=True,
        position=position,
        source_policy=not placement,
        dongle_guard=not placement,
        check_inputs=not placement,
        rise_hold="placement" if placement else 30,
        guard_owner=guard_owner,
        continuous_feedback=not placement,
        adaptive=policy in ("reserve", "adaptive", "responsive", "anticipate"),
        forecast=policy in ("forecast", "adaptive", "responsive", "anticipate"),
        responsive=policy in ("responsive", "anticipate"),
        anticipate=policy == "anticipate",
        available=site.initial.available,
        device_ttl=90,
        gradient=gradient,
        response_delay=2,
        retained_limit=True,
    ) as (item, step):
        step(available=site.initial.available)
        assert item("/Position").GetValue(timeout=2) == position
        with controller(site.address) as proc:
            site.process = proc
            start = time.monotonic()
            for t, x in enumerate(points[1:], 1):
                time.sleep(max(0, start + t - time.monotonic()))
                if proc.poll() is not None or time.monotonic() - start - t >= 1:
                    raise RuntimeError("Lost real-time controller or missed tick")
                audit = step(available=int(x.pv))
                if guard_owner and site.rows[-1]["ownership"] not in (
                    "bound",
                    "confirming",
                ):
                    site.verify_sender()
                    raise AssertionError(
                        (site.rows[-1], site.calls, site.client.get_name_owner(HUB))
                    )
            site.verify_sender()
            assert item(DIAG + "Transport").GetValue(timeout=2) == "loopback"
            site.verify_feedback()
    rows = site.rows
    assert len(rows) == len(points) and site.calls and site.phase_senders
    assert any(q["accepted"] for q in site.requests)
    assert all(site.bank.counts[p] for p in PHASES) and site.bank.active_ticks
    assert sum(r["command"] is not None for r in rows) == audit["accepted"]
    for r in rows:
        assert abs(r["error_w"]) < 1e-6 and 0 <= r["pv_w"] <= r["available_w"]
        if guard_owner:
            if r["t"] == 0:
                assert r["ownership"] == "waiting-owner" and r["command"] is None
                continue
            assert r["ownership"] in ("bound", "confirming"), r
        assert (placement or r["evidence"] == "valid") and r["state"] not in (
            "conflict",
            "ac-stalled",
            "ac-rising",
        ), r
        if r["command"] is not None and r["command"] > r["observed"]:
            assert r["request"] is not None and r["command"] <= r["request"], r
            if not placement:
                assert r["command"] <= r["cap"], r
    return dict(
        build=BUILD,
        mode=mode,
        policy=policy,
        gradient=gradient,
        soc_floor=floor,
        start_soc=points[0].soc,
        end_soc=site.bank.soc,
        source_position=points[0].position,
        modeled_position=position,
        curtailed_wh=sum(r["available_w"] - r["pv_w"] for r in rows) / 3600,
        phase_ticks=site.bank.active_ticks,
        requests=site.requests,
        accepted_loopback=audit["accepted"],
        **metrics(rows),
        rows=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--synthetic", action="store_true")
    source.add_argument("--capture", type=Path)
    parser.add_argument("--trial-dir", type=Path)
    parser.add_argument("--mode", type=int, choices=(1, 2), required=True)
    parser.add_argument("--position", type=int, choices=(1, 2), default=1)
    parser.add_argument(
        "--policy",
        choices=(
            "baseline",
            "forecast",
            "reserve",
            "adaptive",
            "responsive",
            "anticipate",
            "placement",
        ),
        default="responsive",
    )
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    parser.add_argument("--soc-floor", type=int, default=20)
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--segment", type=int, default=1)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--guard-owner", action="store_true")
    parser.add_argument(
        "--full", action="store_true", help="Start a synthetic window at 100% SOC"
    )
    a = parser.parse_args()
    if not 20 <= a.soc_floor <= 100 or a.seconds < 20 or (a.synthetic and a.trial_dir):
        parser.error(
            "Use a 20–100% floor, at least 20 seconds and trial logs with captures only"
        )
    if a.full and a.capture:
        parser.error("Recorded SOC cannot be overridden")
    window = a.segment, a.offset, a.seconds
    try:
        if a.capture:
            opener = gzip.open if a.capture.suffix == ".gz" else open
            with opener(a.capture, "rt", encoding="utf-8") as f:
                profile = Capture(f, trial_windows(a.trial_dir))
                points = replay_window(profile, *window)
                report = profile.report()
        else:
            points = replay_window(synthetic(start_soc=100 if a.full else 87), *window)
            report = dict(source="synthetic")
        result = check(
            points,
            a.mode,
            a.policy,
            a.gradient,
            a.soc_floor,
            a.guard_owner,
            position=a.position,
        )
    except (ValueError, OSError, EOFError, zlib.error) as exc:
        parser.error(str(exc))
    if not a.trace:
        del result["rows"]
    print(
        json.dumps(
            dict(input=report, segment=a.segment, offset=a.offset, **result),
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
