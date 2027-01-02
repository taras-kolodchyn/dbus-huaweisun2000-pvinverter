"""Closed-loop recovery regression tests. Synthetic one-second inputs only."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_grid_return import controller, site, supply, meter  # noqa: E402
from ess_feedback import Feedback, VEBus, ac_return_cap  # noqa: E402
from quattro_balance import balance  # noqa: E402
from simulate_dbus_power_limit import DIAG  # noqa: E402


def test_recovery_expires_even_if_controller_never_settles():
    m = controller()
    m.step(supply=replace(supply(site(0, 1, m.inverter.power)), source=2, active=0))
    for t in range(1, 183):
        m.step(supply=supply(site(t, 1, m.inverter.power)))
        if t == 12:
            assert m.grid_recovery
    assert not m.grid_recovery
    assert m.paths[DIAG + "RecoveryCapWatts"] == 625


def test_recovery_finishes_on_confirmed_stable_output_then_rearms():
    m = controller()
    for t in range(25):
        f = site(t, 1, m.inverter.power, targets=(3000,) * 3)
        s = supply(f)
        if t in (0, 24):
            s = replace(s, source=2, active=0)
        elif t >= 2:
            m.request(6000)
        m.step(supply=s)
        if t == 6:
            assert m.grid_recovery
        if t == 23:
            assert not m.grid_recovery
    assert m.grid_recovery


@pytest.mark.parametrize("changes", [(400, -400, 0), (0, 150, 0), (51, 0, -51)])
def test_false_freshness_and_balanced_phase_swaps_cancel_requests(changes):
    m = controller()
    for t in range(5):
        f = site(t, 1, m.inverter.power)
        s = supply(f)
        if t == 4:
            assert m.request(12000)
            frozen = tuple(a + b for a, b in zip(f.grid, changes))
            s = replace(
                s, evidence=replace(s.evidence, phases=frozen, meter_w=sum(frozen))
            )
        m.step(supply=s)
        if t < 4:
            assert m.paths[DIAG + "Evidence"] == "valid"
    assert m.paths[DIAG + "Evidence"] == "phase-disagreement"
    assert m.paths[DIAG + "CommandWatts"] == 0


def test_dc_budget_drop_forces_cut_without_waiting_for_next_ess_call():
    m = controller()
    for t, charge in enumerate([5000, 5000, 1000]):
        f = site(t, 1, m.inverter.power)
        s = supply(f, False)
        if t == 1:
            assert m.request(11000)
        m.step(
            supply=replace(
                s,
                grid_w=12000,
                evidence=replace(s.evidence, charge_w=charge, load_cap_w=6000),
            )
        )
    assert m.paths[DIAG + "CommandWatts"] == 7000


@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("priority", ["ac", "mppt"])
@pytest.mark.parametrize("charge", [0, 2040])
def test_mppt_cannot_be_counted_as_discharge(mode, priority, charge):
    targets = (225,) * 3
    x = balance(
        mode,
        1,
        (4000,) * 3,
        0,
        targets,
        16320,
        charge=charge,
        mppt=4000,
        priority=priority,
    )
    ve = VEBus(1, 1, x.active_in, x.output, targets, 16320, charge, 4000, priority)
    f = Feedback(1, 1, mode, 0, 14000, x.grid, x.battery, 50, True, True, ve)
    limit = ac_return_cap(f, 1, meter(f), 30000, mppt_used=x.mppt, charge=charge)
    assert 7000 < limit <= int(625 - x.battery)
    assert ac_return_cap(f, 1, meter(f), 30000, mppt_used=0, charge=charge) is None
    assert (
        ac_return_cap(f, 1, meter(f), 30000, mppt_used=x.mppt, charge=charge + 5)
        is None
    )
    after = balance(
        mode,
        1,
        (4000,) * 3,
        limit,
        targets,
        16320,
        charge=charge,
        mppt=4000,
        priority=priority,
    )
    assert min(after.grid) >= 50 / 3 - 1e-6
    assert after.battery >= x.battery


def test_cloud_on_virtual_dongle_does_not_override_the_ramp():
    from simulate_smart_dongle import _Registers

    r = _Registers(30000, 12000, 5, 90, True, 1)
    r.inject("sun", 2000)
    assert r.read(32080) == 2000
    r.inject("sun", 14000)
    assert r.read(32080) == 2000
    r.advance()
    assert r.read(32080) == 3500


def test_dynamic_matrix_keeps_grid_and_source_faults_separate():
    from simulate_grid_return import run

    for mode in (1, 2):
        for rate in (0.5, 5):
            for priority in ("mppt", "ac", "adaptive"):
                report = run(mode, rate, priority)
                rows = report["rows"]
                assert report["grid_seconds"] == sum(
                    r["source"] == "grid" for r in rows
                )
                assert report["peak_export_w"] >= 0
                assert report["mppt_wh"] > 0
                assert report["discharge_wh"] > 0
                assert all(abs(r["error_w"]) < 1e-6 for r in rows)
                assert all(
                    -r["dcl_w"] - 1e-6 <= r["battery_w"] <= r["ccl_w"] + 1e-6
                    for r in rows
                )
                assert all(r["pv_w"] <= r["available_w"] for r in rows)
                assert any(r["state"] == "grid-handoff" for r in rows)
                assert any(r["source"] == "generator" for r in rows)
                assert any(r["source"] == "island" for r in rows)
                assert all(
                    r["command"] in (None, 0) for r in rows if r["source"] != "grid"
                )
                assert any(sum(r["loads"]) == 1000 for r in rows)
                assert any(r["available_w"] == 14000 for r in rows)
                if priority == "adaptive":
                    assert {r["priority"] for r in rows} == {"ac", "mppt"}


def test_transfer_order_and_mixed_solar_event_inputs():
    from simulate_grid_return import source, inputs

    assert [source(t) for t in (5, 10, 20, 24, 28, 32)] == [
        "generator",
        "grid",
        "island",
        "grid",
        "island",
        "grid",
    ]
    assert sum(inputs(49).loads) - sum(inputs(50).loads) == 6000
    assert [inputs(t).available for t in (43, 44)] == [2000, 14000]
    assert [sum(inputs(t).loads) for t in (104, 105)] == [12000, 1000]
    assert inputs(105).ccl == 0
    assert inputs(145).mppt > 0 and inputs(145).ccl > 0
    assert inputs(167).ccl == 0


def test_grid_return_needs_fresh_proposals_after_reboot_during_rise():
    m = controller()
    for t in range(21):
        f = site(t, 1, m.inverter.power)
        s = supply(f)
        if t < 10:
            s = replace(s, source=2, active=0)
        if t in (11, 12, 13, 14, 17, 18, 19):
            assert m.request(12000)
        m.step(supply=s, reboot=t == 14)
        if t == 13:
            assert m.paths[DIAG + "CommandWatts"] > 0
        if 14 <= t <= 18:
            assert m.paths[DIAG + "CommandWatts"] is None
            assert m.paths[DIAG + "State"] != "grid-handoff"
        if t == 19:
            assert m.paths[DIAG + "State"] == "grid-handoff"


def test_adaptive_uses_remaining_charge_budget_even_while_ac_is_catching_up():
    from simulate_grid_return import run

    rows = run(1, 5, "adaptive")["rows"]
    assert rows[160]["priority"] == "ac"
    assert rows[160]["cap"] <= 3000
    assert rows[160]["command"] <= 3000
    assert rows[50]["pv_w"] < rows[50]["observed"]
    assert rows[50]["command"] <= 6000


@pytest.mark.parametrize("fault", ["frozen", "cloud", "slow", "island", "tighter"])
def test_frozen_rise_rolls_back_only_with_confirmed_limit_and_sun(fault):
    m = controller(0.5)
    m.inverter.power = 0
    for t in range(19):
        if 2 <= t <= 4 or t == 17:
            assert m.request(2000 if (t == 17 and fault == "tighter") else 9000)
        if fault != "slow":
            m.inverter.power = 0
        f = site(t, 1, m.inverter.power)
        if fault == "cloud":
            f = replace(f, available=0)
        s = supply(f)
        if t == 0 or (fault == "island" and t == 17):
            s = replace(s, source=2, active=0)
        m.step(supply=s)
        if t == 4:
            assert m.paths[DIAG + "CommandWatts"] > 0
        if t == 17:
            if fault in ("frozen", "tighter"):
                assert m.paths[DIAG + "State"] == "rise-stalled"
                assert m.paths[DIAG + "CommandWatts"] == 0
            elif fault == "island":
                assert m.paths[DIAG + "State"] == "generator-zero"
            else:
                assert m.paths[DIAG + "State"] != "rise-stalled"


@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("rate", [0.5, 5])
def test_matched_full_battery_load_rejection(mode, rate):
    from simulate_grid_return import full_shed

    report = full_shed(mode, rate)
    assert report["peak_export_w"] == 11000
    assert report["charge_wh"] == report["discharge_wh"] == 0
    assert report["mppt_wh"] == 0
    assert report["export_seconds"] == (76 if rate == 0.5 else 10)
    assert report["first_cut_w"] == (950 if mode == 1 else 850)


@pytest.mark.parametrize(
    "field,bad",
    [
        ("mppt_used", -1),
        ("mppt_used", float("nan")),
        ("mppt_reserve", True),
        ("mppt_reserve", 1200),
    ],
)
def test_unverified_mppt_telemetry_cannot_authorize_rise(field, bad):
    m = controller()
    s = supply(site(0, 1, m.inverter.power))
    m.step(supply=replace(s, evidence=replace(s.evidence, **{field: bad})))
    assert m.paths[DIAG + "Evidence"] == "invalid-mppt"
    assert m.paths[DIAG + "CommandWatts"] == 0


@pytest.mark.parametrize("change", [dict(charge_w=1000), dict(mppt_used=1000)])
def test_false_dc_observation_revokes_queued_increase(change):
    m = controller()
    for t in range(6):
        s = supply(site(t, 1, m.inverter.power))
        if t == 5:
            assert m.request(12000)
            s = replace(s, evidence=replace(s.evidence, **change))
        m.step(supply=s)
    assert m.paths[DIAG + "Evidence"] == "dc-disagreement"
    assert m.paths[DIAG + "CommandWatts"] == 0


@pytest.mark.parametrize("offset", [0, 1, 2, 3, 4])
def test_multiple_source_interruptions_cannot_pool_proposals(offset):
    m = controller()
    calls = []
    for t in range(61):
        f = site(t, 1, m.inverter.power)
        s = supply(f)
        transfer = t in (0, 10, 17, 20, 28, 35, 40)
        if t % 5 == offset and m.request(11000):
            calls.append(t)
        if transfer:
            source, active = (2, 0) if t % 2 == 0 else (240, 240)
            s = replace(s, source=source, active=active, island_w=0)
            calls.clear()
        m.step(supply=s)
        cmd = m.paths[DIAG + "CommandWatts"]
        if cmd and cmd > m.paths[DIAG + "ReadbackWatts"]:
            assert len(calls) >= 3 and t == calls[-1]
        if len(calls) < 3:
            assert cmd in (0, None)
    assert m.inverter.limit > 0


@pytest.mark.parametrize("field", ["mppt_used", "charge"])
def test_nonfinite_dc_values_never_expand_recovery_cap(field):
    for value in (True, False, None, float("inf"), float("nan"), -1):
        assert ac_return_cap(site(1, 1), 1, 625, 30000, **{field: value}) is None
