"""Regression cases for dispatch, load shedding and command arbitration."""

import io
import json
from pathlib import Path
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from ess_adaptive import DropRisk  # noqa: E402
from house_dispatch import Schedule, Bill  # noqa: E402
from house_twin import study  # noqa: E402
from house_profile import Point  # noqa: E402
from simulate_dbus_power_limit import DIAG, LIMIT, PowerLimitModel  # noqa: E402


def slot(end=86400, soc=80):
    return dict(end_s=end, target_soc=soc, buy=4, sell=1)


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [slot(10)],
        [slot(86401)],
        [slot(1), slot(1), slot()],
        [slot(soc=79)],
        [slot(soc=101)],
        [slot(soc=True)],
        [slot(float("nan"))],
        [slot() | dict(sell=-1)],
        [slot() | dict(buy=float("inf"))],
        [{}],
        None,
    ],
)
def test_bad_schedule(invalid):
    with pytest.raises(ValueError):
        Schedule(invalid, 80)


def test_slot_boundaries_and_repeat():
    plan = Schedule.read(TOOLS / "house_schedule.json", 80)
    assert plan.at(21599.8)[1] == 1
    assert plan.at(21600)[0].target_soc == 82
    assert plan.at(0) == plan.at(86400)
    with pytest.raises(ValueError):
        study([], schedule=plan, floor=90)


@pytest.mark.parametrize("priority", ["ac", "mppt"])
def test_schedule_constrained_by_charge_discharge_and_islanding(priority):
    plan = Schedule([slot(2, 100), slot(4, 80), slot()], 80)
    rows = [
        Point(i, (7000,) * 3, 0, 0, 90, 100 if i == 0 else 16000, grid=i != 4)
        for i in range(5)
    ]
    trace = io.StringIO()
    result = study(
        rows, anticipate=True, floor=80, schedule=plan, trace=trace, priority=priority
    )
    series = [json.loads(line) for line in trace.getvalue().splitlines()]
    for row in series:
        assert row["goal_dc_w"] == [100, 14000, -16000, -16000, None][row["time"]]
        assert -16000 - 1e-6 <= row["battery_w"] <= 14000 + 1e-6
    for group in result.values():
        for r in group.values():
            d = r["dispatch"]
            assert d["wear_uah"] == pytest.approx(r["discharge_wh"] * 1.19 / 1000)
            assert d["import_uah"] == pytest.approx(r["grid_import_wh"] * 4 / 1000)
            assert len(d["slot_ends"]) == 2 and d["slot_ends"][0]["soc"] < 100
            assert r["unmet_wh"] > 0 and r["island_s"] == 1
            assert r["max_balance_error_w"] < 1e-6


def test_solar_charge_priority_and_no_double_count():
    row = Point(0, (1000,) * 3, 9000, 3000, 90, 4000)
    plan = Schedule([slot()], 80)
    for priority, used in (("mppt", 3000), ("ac", 0)):
        r = study([row], anticipate=True, priority=priority, schedule=plan)["total"][
            "anticipate"
        ]
        assert r["mppt_wh"] * 3600 == pytest.approx(used, abs=0.02)
        assert r["charge_peak_w"] == pytest.approx(4000)
        assert r["dispatch"]["credit_uah"] == pytest.approx(
            r["export_wh"] / 1000, abs=5e-9
        )


def test_end_soc_price_per_segment_without_free_energy():
    bill = Bill()
    bill.match(950 * 3600, 4)
    bill.match(1900 * 3600, 5)
    r = bill.report()
    assert r["equalization_import_wh"] == 3000 and r["matched_cost_uah"] == 14
    rows = [
        Point(t, (500, 1000, 12000), 0, 0, 90, 14000, start=t in (0, 10))
        for t in range(20)
    ]
    plan = Schedule([slot(10, 80), slot(20, 80), slot()], 80)

    def run(points):
        return study(points, anticipate=True, schedule=plan)["total"]["anticipate"][
            "dispatch"
        ]

    both = run(rows)
    assert both["equalization_import_wh"] > 0
    assert both["matched_cost_uah"] == pytest.approx(
        run(rows[:10])["matched_cost_uah"] + run(rows[10:])["matched_cost_uah"]
    )


def test_pump_window_requires_two_matching_cycles():
    risk = DropRisk()
    for t in range(300):
        loads = (1400,) * 3 if 10 <= t % 100 < 80 else (400,) * 3
        margin = risk.observe(t, loads, 100, 150, 2)
        assert risk.due == (253 <= t < 280)
        if t == 253:
            assert margin > 3000
        if t == 252:
            assert 0 < margin < 2000
    assert risk.hold_until == 302


@pytest.mark.parametrize("soc", [None, True, 95, float("nan"), 101])
def test_absent_or_low_soc_disables_margin(soc):
    risk = DropRisk()
    assert risk.observe(0, (3000,) * 3, soc, 150, 2) == 0
    assert risk.observe(1, (100,) * 3, soc, 150, 2) == 0
    assert risk.hold_until == -1


@pytest.mark.parametrize("gradient", [0.5, 5])
def test_no_learning_across_segments_or_single_phase_steps(gradient):
    rows = [
        Point(
            t,
            (1200,) * 3 if t % 100 >= 30 else (200,) * 3,
            5000,
            0,
            100,
            0,
            start=t % 100 == 0,
        )
        for t in range(300)
    ]
    for group in study(rows, gradient=gradient, anticipate=True).values():
        assert group["anticipate"]["predicted_stop_s"] == 0
    risk = DropRisk()
    for t in range(300):
        risk.observe(t, (5000 if t % 100 >= 30 else 0, 300, 300), 100, 150, 2)
        assert not risk.due and not risk.margin


@pytest.mark.parametrize("soc", [95, 100])
def test_high_soc_step_costs_yield_and_reduces_peak(soc):
    rows = [
        Point(t, (3300,) * 3 if t < 100 else (300,) * 3, 14000, 0, soc, 0)
        for t in range(210)
    ]
    for g in study(rows, anticipate=True, floor=80).values():
        a, b = g["responsive"], g["anticipate"]
        if soc == 95:
            assert a["pv_wh"] == b["pv_wh"] and not b["risk_s"]
        else:
            assert b["pv_wh"] < a["pv_wh"]
            assert b["export_wh"] < a["export_wh"]
            assert b["export_peak_w"] < a["export_peak_w"]


def test_post_drop_charge_credit_is_temporary():
    # A nearly full battery briefly accepts charge before saturation.
    plan = Schedule([slot(3600, 98), slot()], 80)
    rows = [
        Point(
            t,
            (4350, 5600, 4200) if t < 100 else (1350, 2600, 1200),
            13675,
            3907,
            99.98,
            14000,
        )
        for t in range(200)
    ]
    trace = io.StringIO()
    g = study(rows, anticipate=True, schedule=plan, trace=trace)["total"]
    assert g["anticipate"]["export_peak_w"] < g["responsive"]["export_peak_w"]
    steps = [json.loads(line) for line in trace.getvalue().splitlines()]
    cuts = [
        row["command"]
        for row in steps
        if row["mode"] == 1
        and row["policy"] == "anticipate"
        and 100 <= row["time"] < 110
        and row["command"] is not None
    ]
    assert cuts and max(cuts) <= 5150


def bound(**kw):
    lab = PowerLimitModel(guard_owner=True, retained_limit=True, **kw)
    lab.ownership.update(":1.8")
    lab.step()
    assert lab.request(9000, sender=":1.8")
    lab.step()
    return lab


@pytest.mark.parametrize(
    "fault",
    [
        "owner-lost",
        "owner-replaced",
        "foreign-sender",
        "foreign-limit",
        "ambiguous-link",
    ],
)
def test_queued_requests_and_fallback_cannot_overwrite_another_writer(fault):
    lab = bound()
    lab.step()
    assert lab.request(7000, sender=":1.8")
    if fault == "owner-lost":
        lab.ownership.update(None)
        lab.ownership.update(":1.8")
    if fault == "owner-replaced":
        lab.ownership.update(":1.9")
    if fault == "foreign-sender":
        assert not lab.request(7000, sender=":1.9")
    if fault == "foreign-limit":
        lab.inverter.limit = 4200
    lab.step(online=fault != "ambiguous-link")
    for _ in range(100):
        lab.step()
        assert not lab.request(8000, sender=":1.8")
        assert lab.paths[DIAG + "Ownership"] == fault
        assert lab.paths[DIAG + "CommandWatts"] is None
        assert lab.paths[LIMIT] is None
    assert lab.paths[DIAG + "CommandCount"] == 1
    assert lab.inverter.limit == (4200 if fault == "foreign-limit" else 9000)


@pytest.mark.parametrize("delay", [1, 2, 3, 4])
def test_old_readback_only_until_confirmation_timeout(delay):
    lab = bound(readback_delay=delay)
    for _ in range(5):
        lab.step()
    assert lab.ownership.state == ("bound" if delay <= 3 else "ambiguous-confirmation")


def test_no_adoption_and_no_unknown_renewals():
    lab = PowerLimitModel(guard_owner=True)
    lab.step()
    assert lab.ownership.state == "waiting-owner" and not lab.request(5000)
    lab.inverter.limit = 5000
    lab.ownership.update(":1.7")
    lab.step()
    assert lab.ownership.state == "foreign-limit"
    lab = bound()
    lab.step()
    assert lab.request(6000, sender=":1.8")
    lab.step(lost_ack=True)
    assert lab.ownership.state == "ambiguous-command"


def test_third_cycle_is_visible_in_both_modes():
    rows = [
        Point(t, (1400,) * 3 if 10 <= t % 100 < 80 else (400,) * 3, 9000, 0, 100, 0)
        for t in range(300)
    ]
    for group in study(rows, anticipate=True).values():
        assert group["anticipate"]["predicted_stop_s"] == 27
        assert group["anticipate"]["risk_s"] == 210


def test_inconsistent_durations_do_not_predict_next_stop():
    risk = DropRisk()
    for t in range(300):
        on = 10 <= t < 60 or 110 <= t < 180 or 210 <= t < 280
        risk.observe(t, (1400,) * 3 if on else (400,) * 3, 100, 150, 2)
        assert not risk.due


def test_hold_cannot_expire_into_a_release_after_owner_loss():
    lab = bound()
    lab.step()
    lab.ownership.update(None)
    for _ in range(120):
        lab.step()
    assert lab.inverter.limit == 9000
    assert lab.paths[DIAG + "FallbackState"] == "inhibited"
    assert lab.paths[DIAG + "CommandCount"] == 1
