"""Safety boundaries of the optional controller experiment. Entirely in memory."""

from dataclasses import replace
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from ess_feedback import Feedback, HOLDS  # noqa: E402
from simulate_venus_ess import Supervisor, VenusPlanner  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, DIAG, LIMIT  # noqa: E402


def sample(t, pv=4000, **changes):
    return replace(
        Feedback(t, 2, 2, pv, 12000, (300, 300, 300), -3000, 50, True, True),
        **changes,
    )


def limited(**kwargs):
    p = VenusPlanner(30000, 10000, rise_hold="adaptive", **kwargs)
    p.tick(0, 10000)
    assert p.request(4000)
    assert p.tick(1, 10000).command_watts == 4000
    return p


def offer(p, t, target=8000, **changes):
    if target is not None:
        assert p.request(target)
    f = sample(t, **changes)
    return p.tick(t, 4000, feedback=f, power=f.pv)


@pytest.mark.parametrize(
    "discharge,delay",
    [
        (2000, 3),
        (1999, 5),
        (1000, 5),
        (999, 10),
        (500, 10),
        (499, 15),
        (200, 15),
        (199, 30),
        (0, 30),
    ],
)
def test_only_sustained_discharge_shortens_hold(discharge, delay):
    p = limited()
    for t in range(2, 2 + delay):
        assert offer(p, t, battery=-discharge).command_watts in (4000, None)
    assert offer(p, 2 + delay, battery=-discharge).command_watts == 4600
    assert p.guard.status["hold_s"] == delay


@pytest.mark.parametrize("hold", HOLDS)
def test_fixed_controls_reproduce_the_selected_delay(hold):
    p = VenusPlanner(30000, 30000, rise_hold=hold)
    p.tick(0, 30000)
    assert p.request(4000)
    p.tick(1, 30000)
    assert p.request(7000)
    for t in range(2, 2 + hold):
        assert p.tick(t, 4000).target_watts == 4000
    assert p.tick(2 + hold, 4000).command_watts == 7000


@pytest.mark.parametrize("bad", [0, True, 3.0, -1, 60, "5", None])
def test_invalid_policy_never_silently_disables_hold(bad):
    with pytest.raises(ValueError):
        VenusPlanner(30000, 30000, rise_hold=bad)


@pytest.mark.parametrize(
    "changes",
    [
        dict(second=4),
        dict(second=6),
        dict(second=True),
        dict(phase_control=False),
        dict(grid_connected=False),
        dict(grid_connected=1),
        dict(position=1),
        dict(mode=1),
        dict(setpoint=100),
        dict(grid=(-1, 2000, 2000)),
        dict(grid=(100, 100)),
        dict(grid=(0, 0, 0)),
        dict(grid=(float("nan"), 300, 300)),
        dict(battery=float("inf")),
        dict(battery=False),
        dict(available=0),
        dict(available=float("nan")),
        dict(pv=3999),
        dict(pv=4001),
        dict(available=4000),
        dict(battery=0),
        dict(battery=500),
    ],
)
def test_no_rise_on_bad_or_changed_data_at_exact_decision_tick(changes):
    p = limited()
    for t in range(2, 5):
        offer(p, t)
    assert offer(p, 5, **changes).target_watts == 4000
    assert offer(p, 6).target_watts == 4000


def test_current_load_rejection_blocks_rise_even_when_previous_tick_had_margin():
    model = PowerLimitModel(rise_hold="adaptive", gradient=100)
    model.step()
    assert model.request(4000)
    model.step()
    for t in range(2, 6):
        assert model.request(8000)

        def read_site(second, power, available):
            assert second == t
            grid = (300, 300, 300) if t < 5 else (-3000, -3000, -3000)
            return sample(second, power, grid=grid)

        model.step(sample_site=read_site)
    assert model.paths[LIMIT] == 4000
    assert model.paths[DIAG + "CommandWatts"] is None
    assert model.supervisor.planner.guard.status["action"] == "no-margin"


@pytest.mark.parametrize(
    "case", ["gap", "duplicate", "missing", "pv-mismatch", "clock-gap"]
)
def test_missing_evidence_cannot_be_reused(case):
    p = limited()
    for t in range(2, 5):
        offer(p, t)
    if case == "gap":
        for t in range(5, 12):
            offer(p, t, None)
        assert offer(p, 12).target_watts == 4000
    else:
        now = {"duplicate": 4, "clock-gap": 6}.get(case, 5)
        assert p.request(8000)
        f = None if case == "missing" else sample(now)
        power = 3999 if case == "pv-mismatch" else 4000
        assert p.tick(now, 4000, feedback=f, power=power).target_watts == 4000


def test_no_synthetic_request_or_heartbeat_and_release_still_confirmed():
    s = Supervisor("lab", 30000, 10000, 3, rise_hold="adaptive")
    assert s.tick(1, 4000, 10000).command_watts == 4000
    for t in range(2, 59):
        plan = s.tick(t, 8000 if t == 2 else None, 4000, feedback=sample(t), power=4000)
        assert plan.command_watts in (4000, None)
        assert s.deadline == 62
    assert s.tick(59, None, 4000).command_watts == 10000
    s.tick(60, None, 10000)
    assert s.fallback_state == "on-time" and s.confirmed_at == 60


def test_throttle_uses_lowest_request_and_smallest_grid_margin():
    p = limited()
    for t in range(2, 5):
        offer(p, t, 4050.9 if t == 3 else 7000)
    assert offer(p, 5).command_watts == 4050
    p = limited()
    for t in range(2, 5):
        offer(p, t, grid=(50 if t == 3 else 300, 700, 800))
    assert offer(p, 5).command_watts == 4100


def test_total_and_per_phase_apply_different_import_constraints():
    for mode, expected in [(1, 4600), (2, 4000)]:
        p = limited()
        for t in range(2, 6):
            plan = offer(p, t, grid=(-100, 500, 500), mode=mode)
        assert plan.target_watts == expected


def test_pending_cut_survives_a_rebound_before_confirmation():
    p = limited()
    assert p.request(0) and p.request(7000)
    assert p.tick(2, 10000).state == "confirming"
    assert p.request(9000)
    assert p.tick(3, 4000, feedback=sample(3), power=4000).command_watts == 0


def test_new_reduction_during_ramp_is_applied_even_when_site_is_missing():
    p = limited()
    assert offer(p, 2, 7000, pv=9000).target_watts == 4000
    assert p.guard.status["during_ramp"]
    assert offer(p, 3, 1500, pv=7500).command_watts == 1500
    assert p.guard.status["during_ramp"]
    assert p.request(0)
    assert p.tick(4, 1500).command_watts == 0


def test_cannot_unlock_a_second_rise_using_previous_settled_interval():
    p = limited()
    for t in range(2, 6):
        plan = offer(p, t)
    assert plan.command_watts == 4600
    for t in range(6, 12):
        assert p.request(10000)
        power = 4400 if t < 9 else 4600
        assert (
            p.tick(t, 4600, feedback=sample(t, power), power=power).target_watts == 4600
        )
    assert p.request(10000)
    assert p.tick(12, 4600, feedback=sample(12, 4600), power=4600).command_watts == 5200


@pytest.mark.parametrize(
    "failure", ["reboot", "disconnect", "hang", "foreign", "refuse"]
)
def test_interruptions_cannot_replay_an_armed_rise(failure):
    s = Supervisor("lab", 30000, 10000, 3, rise_hold="adaptive")
    s.tick(1, 4000, 10000)
    for t in range(2, 5):
        assert (
            s.tick(t, 8000, 4000, feedback=sample(t), power=4000).target_watts == 4000
        )
    if failure == "refuse":
        assert (
            s.tick(5, 8000, 4000, feedback=sample(5), power=4000).command_watts == 4600
        )
        for t in range(6, 9):
            plan = s.tick(t, 8000, 4000, feedback=sample(t), power=4000)
            assert plan.command_watts is None
        assert plan.state == "unconfirmed"
        return
    for t in range(5, 11):
        reason = failure if t == 5 and failure in ("reboot", "hang") else None
        readback = 3900 if failure == "foreign" else 4000
        if failure == "disconnect" and t == 5:
            readback = None
        plan = s.tick(
            t,
            8000 if t == 5 else None,
            readback,
            failure=reason,
            feedback=sample(t),
            power=4000,
        )
        # Recovery can release a journaled command, never replay an ESS rise.
        assert plan.command_watts in (None, 4000, 10000)
        if plan.command_watts == 10000:
            assert plan.state == "restore" and failure != "foreign"


@pytest.mark.parametrize("ttl", [10, 30, 60, 90, 120])
def test_seeded_sequences_keep_requests_and_external_ceiling_authoritative(ttl):
    rng = random.Random(610 + ttl)
    p = VenusPlanner(30000, 9500, device_ttl=ttl, rise_hold="adaptive")
    readback = 9500
    p.tick(0, readback)
    last = None
    raises = cuts = 0
    for t in range(1, 1501):
        target = rng.choice([None, None, 0, 1200, 4000, 7600, 8400.8, 12000, 30000])
        if target is not None:
            if p.request(target):
                last = int(target)
            else:
                assert ttl == 60 and p.previous is not None and target < readback
                assert p.pending is None
                target = None
        f = sample(
            t, readback, grid=rng.choice([(300, 400, 500)] * 5 + [(-1, 1000, 2000)])
        )
        plan = p.tick(t, readback, feedback=f, power=readback)
        cmd = plan.command_watts
        if cmd is None:
            continue
        assert 0 <= cmd <= 9500
        if last is not None:
            assert cmd <= last
        if cmd > readback:
            raises += 1
            assert target is not None and cmd <= target
            assert cmd - readback <= min(600, 3 * min(f.grid) - 50)
        if cmd < readback:
            cuts += 1
        readback = cmd
    assert raises and cuts


def test_full_minute_timer_requires_retry_after_readback_and_keeps_deadline():
    s = Supervisor("lab", 30000, 10000, 3, device_ttl=60, rise_hold="adaptive")
    assert s.tick(1, 4000, 10000).command_watts == 4000
    assert s.tick(2, 0, 10000).state == "confirming"
    assert s.accepted is None and s.deadline == 61
    assert s.tick(3, None, 4000).command_watts is None
    assert s.tick(4, 0, 4000).command_watts == 0
    assert s.deadline == 64


def test_remainder_needs_another_request_and_fresh_import_after_every_step():
    p = limited()
    for t in range(2, 6):
        result = offer(p, t)
    assert result.command_watts == 4600
    for t in range(6, 10):
        assert (
            p.tick(t, 4600, feedback=sample(t, 4600), power=4600).command_watts is None
        )
    assert p.request(5100)
    assert p.tick(10, 4600, feedback=sample(10, 4600), power=4600).command_watts == 5100


def test_available_pv_is_an_independent_cap_and_only_overlap_is_reported():
    p = limited()
    for t in range(2, 33):
        plan = offer(p, t, target=30000, available=4137, battery=-6000)
        assert p.guard.status["discharge_w"] == 137
        if t < 32:
            assert plan.target_watts == 4000
    assert plan.command_watts == 4137


def test_zero_limit_requires_ess_permission_even_with_large_discharge():
    p = limited()
    assert offer(p, 2, 0).command_watts == 0
    for t in range(3, 48):
        if t % 5 == 0:
            assert p.request(0)
        f = sample(t, 0, battery=-9000)
        plan = p.tick(t, 0, feedback=f, power=0)
        assert plan.target_watts == 0
        assert plan.command_watts in (None, 0)


def test_no_sun_cannot_arm_a_rise_from_a_discharge_alone():
    p = limited()
    for t in range(2, 42):
        assert offer(p, t, pv=0, available=0, battery=-9000).target_watts == 4000
        assert p.guard.status["discharge_w"] == 0
    assert offer(p, 42).target_watts == 4000


@pytest.mark.parametrize("delay", [1, 2, 3, 4])
def test_late_readback_cannot_silently_bypass_a_failed_confirmation(delay):
    model = PowerLimitModel(rise_hold="adaptive", readback_delay=delay, gradient=100)
    model.step()
    assert model.request(4000)
    model.step()
    for t in range(2, 12):
        ok = model.request(8000)
        model.step(sample_site=lambda tick, pv, available: sample(tick, pv))
        if delay > 3 and t >= 4:
            assert model.paths[LIMIT] is None
            assert model.paths[DIAG + "CommandWatts"] is None
            assert t == 4 or not ok
        elif t < 1 + delay + 3:
            assert model.paths[DIAG + "CommandWatts"] in (None, 4000)
    if delay <= 3:
        assert model.paths[LIMIT] > 4000
    else:
        assert model.paths[DIAG + "FallbackState"] == "unknown"


@pytest.mark.parametrize("cut", [0, 1200, 3999])
def test_emergency_cut_at_rise_boundary_cancels_the_old_request(cut):
    p = limited()
    for t in range(2, 5):
        offer(p, t)
    plan = offer(p, 5, cut)
    assert plan.command_watts <= cut and plan.state == "tighten"
    for t in range(6, 14):
        assert p.tick(t, cut, feedback=sample(t, cut), power=cut).target_watts <= cut


def test_fixed_hold_cannot_be_shortened_by_adaptive_feedback():
    planner = VenusPlanner(30000, 10000, rise_hold=30)
    planner.tick(0, 10000)
    assert planner.request(4000)
    assert planner.tick(1, 10000).command_watts == 4000
    for t in range(2, 32):
        assert offer(planner, t, battery=-3000).target_watts == 4000
    assert offer(planner, 32, battery=-3000).command_watts == 8000
