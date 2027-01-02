"""Offline house policy and replay regressions."""

import sys
from pathlib import Path
import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS.parent / "tests" / "integration"))
sys.path.insert(0, str(TOOLS))
from house_profile import Point  # noqa: E402


def test_floor_clamps_discharge_without_inventing_charge():
    from house_twin import study

    for soc in (79, 80, 80.001):
        r = study([Point(t, (3000,) * 3, 0, 0, soc, 0) for t in range(4)], floor=80)[
            "total"
        ]["baseline"]
        assert r["soc_end"] == min(80, soc)
        assert r["discharge_wh"] == pytest.approx(max(0, soc - 80) * 768, abs=1e-4)


@pytest.mark.parametrize("floor", [True, 4, 101, float("nan")])
def test_bad_soc_floor_rejected(floor):
    from house_twin import study

    with pytest.raises(ValueError):
        study([], floor=floor)


def test_reserve_releases_only_after_stable_low_load():
    from ess_adaptive import responsive_reserve as calc

    args = dict(
        soc=100,
        free=0,
        absorbed=0,
        load=800,
        swing=0,
        stable=60,
        lag=2,
        rate=150,
        pump=False,
    )
    base = calc(500, 50, **args)
    assert 50 <= base < 500
    for change in (
        dict(stable=29),
        dict(swing=150),
        dict(pump=True),
        dict(load=5000),
        dict(soc=None),
        dict(lag=9),
    ):
        assert calc(500, 50, **(args | change)) == 500
    assert calc(500, 50, **(args | dict(rate=1500))) < base
    assert calc(500, 50, **(args | dict(soc=85, free=3000, absorbed=1500))) < base
    assert calc(500, 50, **(args | dict(free=3000))) == base


def test_opt_in_does_not_change_other_policies_or_borrow_missing_time():
    from house_twin import study

    rows = [
        Point(t, (250,) * 3, 10000, 0, 100, 0, start=t in (0, 600)) for t in range(615)
    ]
    older = study(rows)
    extra = study(rows, responsive=True)
    for m, g in extra.items():
        r = g.pop("responsive")
        assert g == older[m]
        assert r["pv_wh"] > g["adaptive"]["pv_wh"]
        assert r["soc_max"] <= 100 and r["relaxed_s"] > 0
        assert r["relaxed_s"] <= 571 and r["segments"] == 2


def test_pump_risk_prevents_margin_reduction():
    from house_twin import study

    rows = [Point(t, (1400,) * 3, 10000, 0, 100, 0) for t in range(100)]
    assert study(rows, responsive=True)["total"]["responsive"]["relaxed_s"] == 0


def test_stock_controller_window_rejects_mixed_topology_and_gaps():
    from house_profile import replay_window
    from dataclasses import replace

    pts = [
        Point(t, (500,) * 3, 1500, 0, 81, 100, start=t in (0, 32)) for t in range(65)
    ]
    assert replay_window(pts, 2, 1, 30) == pts[33:63]
    for i in (0, 1, 2):
        with pytest.raises(ValueError):
            replay_window(pts, 1, i, 33)
    for edits in (dict(grid=False), dict(target=100), dict(time=100), dict(position=2)):
        bad = pts[:]
        bad[12] = replace(pts[12], **edits)
        with pytest.raises(ValueError):
            replay_window(bad, 1, 0, 25)


def test_controller_preserves_gross_load_and_dc_budgets():
    from house_profile import as_site_input

    x = Point(5, (1000, 2000, 3000), 1050.9, 350, 84, 5000, outside=(150,) * 3)
    v = as_site_input(x)
    assert v.loads == (1000, 2000, 3000) and v.available == 1050
    assert v.ccl * 51 == pytest.approx(5000)
    assert v.dcl * 51 == pytest.approx(16000)
    assert v.mppt == 350


def test_controller_window_rejects_short_or_empty_data():
    from house_profile import replay_window

    for args in ((1, 0, 1), (0, 0, 5), (1, -1, 10), (1, 0, 0)):
        with pytest.raises(ValueError):
            replay_window([], *args)


def test_controller_lab_uses_measured_pv_and_quattro_targets_only():
    from check_house_controller import HouseSite
    from quattro_balance import PHASES

    pts = [
        Point(i, (2100, 2400, 3000), 5000, 350, 80, 5000, target=70, outside=(300,) * 3)
        for i in range(3)
    ]
    site = HouseSite(pts, 1, 80)
    first = site.sample(0, 2100, 5000)
    assert first.grid_w == 7500 - 2100 + 2100 - 70
    assert first.feedback.ve is None
    assert first.evidence.mppt_reserve == 350
    for path in PHASES:
        site.bank.receive(1, path, 125)
    second = site.sample(1, 3100, 5000)
    assert second.feedback.ve.targets == (125,) * 3
    assert second.feedback.pv == 3100
    assert second.evidence.load_cap_w == 7500 and second.feedback.setpoint == 70
    assert second.feedback.battery >= -350.001
    assert second.feedback_issue(1) is None
    assert second.evidence.issue(1, 3100, 30000, grid=True) is None


def test_slow_mppt_drift_does_not_freeze_recovery_under_small_steady_load():
    from house_twin import study

    rows = [
        Point(t, (250,) * 3 if t < 70 else (850,) * 3, 6000, 460 + t % 30, 85, 0)
        for t in range(400)
    ]
    g = study(rows, responsive=True)["total"]
    assert g["responsive"]["discharge_wh"] < g["adaptive"]["discharge_wh"] - 30
    assert g["responsive"]["export_wh"] <= g["adaptive"]["export_wh"] + 0.01


def test_mppt_hold_never_relaxes_while_charging_or_under_pump_load():
    from house_twin import Run

    for load, mppt in [(250, 1200), (1300, 10)]:
        r = Run(1, "responsive", 0.5, 2)
        for t in range(80):
            r.step(Point(t, (load,) * 3, 12000, mppt + t % 20, 85, 5000), None)
        assert not r.model.adaptive.steady


def test_unbalanced_appliance_with_falling_mppt_can_replace_discharge():
    from house_twin import Run

    r = Run(1, "responsive", 0.5, 2)
    for t in range(100):
        r.step(Point(t, (310, 230, 2610), 200, 490 - t // 4, 87, 5000), None)
    assert r.model.adaptive.steady
    assert not r.model.adaptive.relaxed


def test_switching_load_between_phases_resets_hold_and_restores_reserve():
    from house_twin import Run

    r = Run(2, "responsive", 0.5, 2)
    for t in range(50):
        r.step(Point(t, (250,) * 3, 100, 0, 99, 0), None)
    assert r.model.adaptive.relaxed
    r.step(Point(50, (0, 500, 250), 100, 0, 99, 0), None)
    assert not r.model.adaptive.relaxed and not r.model.adaptive.steady


def test_new_policy_drops_history_after_loss_of_supply():
    from house_twin import Run

    r = Run(1, "responsive", 0.5, 2)
    for t in range(50):
        r.step(Point(t, (250,) * 3, 12000, 0, 99, 0), None)
    assert r.model.adaptive.relaxed
    r.step(Point(50, (250,) * 3, 12000, 0, 99, 0, grid=False), None)
    assert not r.model.adaptive.relaxed
    assert not r.model.adaptive.window
    for t in range(51, 79):
        r.step(Point(t, (250,) * 3, 12000, 0, 99, 0), None)
        assert not r.model.adaptive.relaxed


def test_synthetic_full_battery_window_keeps_site_profile_and_starts_without_room():
    from house_profile import synthetic, replay_window
    from check_house_controller import HouseSite

    window = replay_window(synthetic(start_soc=100), 1, 45270, 65)
    assert sum(window[31].loads) - sum(window[32].loads) == 9000
    site = HouseSite(window, 1, 80)
    supply = site.sample(0, window[0].pv, window[0].pv)
    assert supply.evidence.charge_w == 0 and site.bank.soc == 100
