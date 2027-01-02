"""Matched AC-Out grid return trials, with identical loads and ESS requests."""

from dataclasses import replace
from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ess_feedback import Feedback, VEBus, ac_return_cap, grid_import  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import balance  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel, Supply  # noqa: E402

LOADS = (2000, 3000, 4000)
RATING = 30000


def site(t, mode, pv=0, loads=LOADS, targets=(225, 225, 225), discharge=16320):
    flow = balance(mode, 1, loads, pv, targets, discharge)
    ve = VEBus(t, 1, flow.active_in, flow.output, targets, discharge)
    return Feedback(t, 1, mode, pv, 12000, flow.grid, flow.battery, 50, True, True, ve)


def meter(f):
    return max(0, int(f.pv + grid_import(f.mode, f.grid) - f.setpoint))


def supply(f, enabled=True):
    t = f.second
    e = Evidence(t, (t,) * 3, f.grid, sum(f.grid), f.pv, t, 0, sum(LOADS))
    return Supply(
        t, 1, 1, True, grid_w=meter(f), evidence=e, feedback=f if enabled else None
    )


@pytest.mark.parametrize("mode,expected", [(1, 8950), (2, 5950)])
def test_ac_cap_excludes_converter_losses_and_respects_weakest_phase(mode, expected):
    f = site(1, mode)
    assert meter(f) == 625
    assert -f.battery > sum(f.ve.output) - sum(f.grid)
    # The exact 50 W boundary can round just below 50 on three phases.
    assert expected - 1 <= ac_return_cap(f, 1, 625, RATING) <= expected
    assert ac_return_cap(f, 1, 500, RATING) is None


@pytest.mark.parametrize(
    "changes",
    [
        dict(grid_connected=False),
        dict(phase_control=False),
        dict(second=0),
        dict(ve=None),
        dict(position=2),
        dict(battery=-1),
        dict(battery=0),
        dict(battery=float("nan")),
        dict(grid=(0, 0, 0)),
    ],
)
def test_invalid_feedback_cannot_add_room(changes):
    assert ac_return_cap(replace(site(1, 1), **changes), 1, 625, RATING) is None


@pytest.mark.parametrize(
    "changes",
    [
        dict(active_input=0),
        dict(active_input=True),
        dict(second=2),
        dict(output=(1, 2, 3)),
        dict(targets=None),
        dict(active_in=(1, 2, 3)),
        dict(discharge_limit=0),
        dict(charge_limit=1000),
        dict(mppt=500),
        dict(output=(None, 0, 0)),
    ],
)
def test_unverified_bus_cannot_add_room(changes):
    f = site(1, 1)
    assert (
        ac_return_cap(replace(f, ve=replace(f.ve, **changes)), 1, 625, RATING) is None
    )


@pytest.mark.parametrize("mode", [1, 2])
def test_seeded_displacement_respects_phase_and_dc_balance(mode):
    rng = random.Random(3900 + mode)
    increased = 0
    for _ in range(500):
        loads = tuple(rng.randrange(200, 9000) for _ in range(3))
        pv = rng.randrange(12001)
        targets = tuple(rng.randrange(-200, 2000) for _ in range(3))
        discharge = rng.choice((0, 2000, 12000, 16320))
        f = site(1, mode, pv, loads, targets, discharge)
        target = ac_return_cap(f, 1, meter(f), RATING)
        if target is None or target <= meter(f):
            continue
        increased += 1
        assert target <= grid_import(mode, loads) - 50 + 1e-6
        assert target <= pv + grid_import(mode, f.grid) - 50 - f.battery + 1e-6
        for w in (target, (pv + target) // 2):
            future = balance(mode, 1, loads, w, targets, discharge)
            assert grid_import(mode, future.grid) >= 50 - 1e-6
            assert future.battery >= f.battery - 1e-6
    assert increased > 50


def controller(gradient=5):
    return PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        response_delay=2,
        gradient=gradient,
        device_ttl=90,
        retained_limit=True,
    )


def paired_trial(mode, gradient, enabled):
    m = controller(gradient)
    for t in range(85):
        f = site(t, mode, m.inverter.power)
        m.step(supply=replace(supply(f), source=2, active=0))
    assert m.inverter.power == 0
    discharge = 0
    commands = []
    for t in range(85, 211):
        f = site(t, mode, m.inverter.power)
        if t % 5 == 1:
            assert m.request(6100 if t <= 96 else 12000)
        m.step(supply=supply(f, enabled))
        discharge += max(0, -f.battery) / 3600
        assert grid_import(mode, f.grid) >= 50 - 1e-6
        cmd = m.paths[DIAG + "CommandWatts"]
        if cmd is not None:
            assert cmd <= m.paths[DIAG + "RecoveryCapWatts"]
            if cmd > m.paths[DIAG + "ReadbackWatts"]:
                assert t % 5 == 1
            commands.append((t, cmd))
    return discharge, commands


@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("gradient", [0.5, 5])
def test_matched_grid_return_preserves_three_calls_and_reduces_discharge(
    mode, gradient
):
    before, old = paired_trial(mode, gradient, False)
    after, new = paired_trial(mode, gradient, True)
    # The protective zero lease renews before the third proposal arrives.
    assert old[0] == new[0] == (93, 0)
    assert old[1] == (96, 625)
    assert new[1] == (96, 6100 if mode == 1 else 5950)
    assert after < 0.6 * before
    # Per Phase can only exceed the initial weakest-phase bound later,
    # via small steps that preview a balanced three-converter transfer.
    assert new[-1][1] > 8000
    for (_, old_limit), (_, limit) in zip(new[1:], new[2:]):
        assert 0 <= limit - old_limit <= 600


def test_no_credit_before_transfer_and_stale_phase_cancels_handoff():
    m = controller()
    m.inverter.power = 0
    m.step(supply=supply(site(0, 1, 0)))
    assert m.paths[DIAG + "RecoveryCapWatts"] == 625
    for t in range(1, 15):
        m.step(supply=replace(supply(site(t, 1, m.inverter.power)), source=2, active=0))
    for t in range(15, 23):
        s = supply(site(t, 1, m.inverter.power))
        if t in (16, 17, 18, 20, 21, 22):
            assert m.request(7200)
        if t == 18:
            s = replace(s, evidence=replace(s.evidence, phase_ticks=(18, 17, 18)))
        m.step(supply=s)
        if t < 22:
            assert m.paths[DIAG + "CommandWatts"] in (None, 0)
    assert m.paths[DIAG + "CommandWatts"] == 7200
    assert m.request(0)
    m.step(supply=supply(site(23, 1, m.inverter.power)))
    assert m.paths[DIAG + "CommandWatts"] == 0


@pytest.mark.parametrize(
    "case,limit",
    [
        ("missing-bus", 625),
        ("stale-bus", 625),
        ("wrong-input", 625),
        ("independent", 350),
        ("weak-load", 1800),
        ("last-request", 1400),
        ("first-request", 1200),
        ("bms", 0),
        ("generator", 0),
        ("stale-phase", 0),
        ("meter-mismatch", 0),
        ("missing-proposal", 0),
        ("island", 0),
    ],
)
def test_handoff_rechecks_current_sample_and_prior_authority(case, limit):
    m = controller()
    for t in range(12):
        s = supply(site(t, 1, m.inverter.power))
        m.step(supply=replace(s, source=2, active=0))
    for t in range(12, 16):
        f = site(t, 1, m.inverter.power)
        s = supply(f)
        if t == 15:
            if case == "missing-bus":
                s = replace(s, feedback=None)
            if case == "stale-bus":
                s = replace(s, feedback=replace(f, second=t - 1))
            if case == "wrong-input":
                s = replace(s, feedback=replace(f, ve=replace(f.ve, active_input=0)))
            if case == "independent":
                s = replace(s, grid_w=350)
            if case == "weak-load":
                s = replace(s, evidence=replace(s.evidence, load_cap_w=1800))
            if case == "bms":
                s = replace(s, bms=False)
            if case == "generator":
                s = replace(s, source=2, active=0)
            if case == "stale-phase":
                s = replace(s, evidence=replace(s.evidence, phase_ticks=(14, 15, 15)))
            if case == "meter-mismatch":
                s = replace(s, evidence=replace(s.evidence, meter_w=0))
            if case == "island":
                s = replace(s, source=240, active=240, island_w=8000)
        if t >= 13 and not (t == 15 and case == "missing-proposal"):
            assert m.request(9000)
            if case == "last-request" and t == 15:
                assert m.request(1400)
            if case == "first-request" and t == 13:
                assert m.request(1200)
        m.step(supply=s)
        if t < 15:
            assert m.inverter.limit == 0
    assert m.inverter.limit == limit
