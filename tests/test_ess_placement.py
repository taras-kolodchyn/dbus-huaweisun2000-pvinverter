"""Position-specific rise checks in the synthetic, grid-connected lab."""

from dataclasses import replace
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from ess_feedback import Feedback, VEBus, grid_import, placement_room  # noqa: E402
from quattro_balance import balance  # noqa: E402
from simulate_venus_ess import VenusPlanner  # noqa: E402

LOADS = (2000, 3000, 4000)


def site(t, pos=2, mode=2, pv=6000, targets=None, loads=LOADS, discharge=16320):
    if targets is None:
        targets = tuple(w + (pv / 3 if pos == 2 else 0) for w in (200, 225, 225))
    flow = balance(mode, pos, loads, pv, targets, discharge)
    ve = VEBus(t, 1, flow.active_in, flow.output, targets, discharge)
    return Feedback(
        t, pos, mode, pv, 12000, flow.grid, flow.battery, 50, True, True, ve
    )


def limited(pv=6000, ceiling=10000):
    p = VenusPlanner(30000, ceiling, rise_hold="placement")
    p.tick(0, ceiling)
    assert p.request(pv)
    assert p.tick(1, ceiling).command_watts == pv
    return p


def step(p, f, request=8000):
    if request is not None:
        assert p.request(request)
    return p.tick(f.second, 6000, feedback=f, power=f.pv)


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("first,last", [(6100, 6500), (6500, 6100), (8000, 8000)])
def test_repeated_demand_and_latest_ess_cap(pos, first, last):
    p = limited()
    for t in range(2, 5):
        assert step(p, site(t, pos), first if t == 2 else None).target_watts == 6000
    expected = (first + last) // 2 if pos == 2 else first
    assert step(p, site(5, pos), last).command_watts == min(expected, last, 6550)


def test_upstream_total_uses_sum_even_if_one_phase_exports():
    targets = (2667, 2667, 3317)
    total = site(1, mode=1, pv=8000, targets=targets)
    assert total.grid[0] < 0 and sum(total.grid) == pytest.approx(651)
    assert placement_room(total, 600, 30000) == 600
    per_phase = site(1, mode=2, pv=8000, targets=targets)
    assert placement_room(per_phase, 600, 30000) == 0


def test_upstream_respects_target_even_when_discharge_limit_forces_more_import():
    f = site(1, mode=1, targets=(2050, 2050, 2050), discharge=0)
    assert sum(f.grid) == 3000
    assert placement_room(f, 600, 30000) == 100


def test_downstream_full_battery_limits_phase_transfer_at_exact_watt_boundary():
    targets = (200, 225, 250)
    p = limited(8592)
    for t in range(2, 33):
        f = site(t, 1, pv=8592, targets=targets)
        assert f.battery == 0
        assert p.request(9500)
        plan = p.tick(t, 8592, feedback=f, power=f.pv)
        if t < 32:
            assert plan.target_watts == 8592
    assert int(min(f.grid) * 3 - 50) == 75
    assert p.guard.status["placement_room_w"] == 27
    assert plan.command_watts == 8619
    assert min(balance(2, 1, LOADS, 8619, targets).grid) * 3 >= 50
    assert min(balance(2, 1, LOADS, 8620, targets).grid) * 3 < 50
    assert min(balance(2, 1, LOADS, 8667, targets).grid) < 0


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize(
    "bad",
    [
        None,
        dict(second=4),
        dict(second=True),
        dict(active_input=False),
        dict(active_input=2),
        dict(active_in=(1, 2, 3)),
        dict(output=(-9999, 0, 0)),
        dict(output=(False, 2, 3)),
        dict(targets=(200, 225)),
        dict(targets=None),
        dict(targets=(1, float("nan"), 0)),
        dict(discharge_limit=-1),
        dict(discharge_limit=float("inf")),
        dict(discharge_limit=0),
    ],
)
def test_incoherent_vebus_discards_evidence_without_blocking_a_cut(pos, bad):
    p = limited()
    for t in range(2, 5):
        step(p, site(t, pos))
    f = site(5, pos)
    f = replace(f, ve=replace(f.ve, **bad) if bad else None)
    assert step(p, f).target_watts == 6000
    assert p.guard.status["response"] == "invalid-placement"
    assert not p.guard.history
    assert step(p, site(6, pos)).target_watts == 6000
    assert p.request(0)
    assert step(p, replace(f, second=7)).command_watts == 0


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize(
    "changed",
    [
        dict(grid=(1000, 1000, 1000)),
        dict(battery=-5000),
        dict(phase_control=False),
        dict(grid_connected=False),
        dict(available=6000),
        dict(pv=5999),
        dict(mode=1),
        dict(setpoint=60),
    ],
)
def test_no_rise_when_feedback_changes_or_becomes_unusable(pos, changed):
    p = limited()
    for t in range(2, 5):
        step(p, site(t, pos))
    assert step(p, replace(site(5, pos), **changed)).target_watts == 6000


@pytest.mark.parametrize("pos", (1, 2))
def test_input_switch_requires_fresh_context_and_ac_in_2_requires_input_two(pos):
    p = limited()
    for t in range(2, 5):
        step(p, site(t, pos))
    for t in range(5, 9):
        f = site(t, pos)
        plan = step(p, replace(f, ve=replace(f.ve, active_input=0)))
        assert plan.target_watts == (6550 if pos == 1 and t == 8 else 6000)


@pytest.mark.parametrize("pos", (1, 2))
def test_no_autonomous_increase_before_watchdog_or_above_ceiling(pos):
    p = limited(ceiling=6200)
    for t in range(2, 6):
        plan = step(p, site(t, pos))
    assert plan.command_watts == 6200
    p = limited()
    step(p, site(2, pos))
    for t in range(3, 59):
        assert step(p, site(t, pos), None).target_watts == 6000
    assert step(p, site(59, pos), None).command_watts == 10000


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("mode", (1, 2))
def test_seeded_steps_preserve_import_under_unchanged_load_and_targets(pos, mode):
    rng = random.Random(39100 + 10 * mode + pos)
    rises = 0
    for _ in range(500):
        loads = tuple(rng.randint(0, 11000) for _ in range(3))
        pv = rng.randint(0, 11500)
        discharge = rng.choice((0, 2500, 16320))
        targets = tuple(
            rng.randint(-250, 1500) + (pv / 3 if pos == 2 else 0) for _ in range(3)
        )
        f = site(1, pos, mode, pv, targets, loads, discharge)
        margin = grid_import(mode, f.grid) - f.setpoint
        room = int(min(600, margin, f.available - pv))
        bound = placement_room(f, room, 30000)
        assert 0 <= bound <= max(0, room)
        if not bound:
            continue
        rises += 1
        for extra in {1, bound, rng.randint(1, bound)}:
            predicted = balance(mode, pos, loads, pv + extra, targets, discharge)
            assert grid_import(mode, predicted.grid) >= f.setpoint - 1e-6
    assert rises > 50


@pytest.mark.parametrize("pos", (1, 2))
def test_temporary_small_margin_caps_entire_rise_window(pos):
    p = limited()
    offset = 2000 if pos == 2 else 0
    for t in range(2, 6):
        targets = (offset + 20,) * 3 if t == 3 else None
        plan = step(p, site(t, pos, targets=targets))
    assert plan.command_watts == 6010


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("event", ("request-gap", "tick-gap", "offline", "unconfirmed"))
def test_cannot_reuse_missing_or_unconfirmed_feedback(pos, event):
    p = limited()
    for t in range(2, 5):
        step(p, site(t, pos))
    if event == "request-gap":
        for t in range(5, 11):
            step(p, site(t, pos), None)
        assert step(p, site(11, pos)).target_watts == 6000
    elif event == "tick-gap":
        assert step(p, site(6, pos)).target_watts == 6000
    elif event == "offline":
        assert p.tick(5, None).state == "offline"
        assert not p.guard.history
        assert not p.request(8000)
    else:
        assert step(p, site(5, pos)).command_watts == 6550
        assert p.request(8000)
        assert p.tick(6, 6000, feedback=site(6, pos), power=6000).command_watts is None
        assert p.guard.status["response"] == "unconfirmed"
        assert not p.guard.history


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize(
    "draw,upstream,downstream",
    [(199, 30, 30), (200, 15, 5), (500, 10, 5), (599, 10, 5), (600, 3, 3)],
)
def test_discharge_thresholds_by_position(pos, draw, upstream, downstream):
    p = limited()
    f = site(2, pos, discharge=draw)
    assert f.battery == pytest.approx(-draw)
    step(p, replace(f, battery=-draw))
    assert p.guard.status["hold_s"] == (upstream if pos == 2 else downstream)


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("mode", (1, 2))
def test_load_drop_on_decision_tick_blocks_rise_and_accepts_zero(pos, mode):
    p = limited()
    for t in range(2, 5):
        step(p, site(t, pos, mode))
    f = site(5, pos, mode, loads=(0, 0, 0))
    assert sum(f.grid) < 0
    assert step(p, f).target_watts == 6000
    assert not p.guard.history
    assert step(p, site(6, pos, mode, loads=(0, 0, 0)), 0).command_watts == 0
