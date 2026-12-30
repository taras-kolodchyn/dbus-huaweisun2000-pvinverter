import csv
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from simulate_ac_coupling import Case, simulate  # noqa: E402


@pytest.mark.parametrize("pv", [0, 1000, 3000, 6000, 10000, 12400, 14000])
@pytest.mark.parametrize("remaining", [0, 1000])
def test_full_battery_without_control(pv, remaining):
    r = simulate(Case(pv_w=pv, loads_w=(remaining / 3,) * 3))
    excess = max(0, pv - remaining)
    assert r["peak_unabsorbed_w"] == pytest.approx(excess)
    assert r["end_unabsorbed_w"] == pytest.approx(excess)
    assert r["unabsorbed_wh"] == pytest.approx(excess / 30)
    assert r["battery_charge_wh"] == 0
    assert r["unabsorbed_s"] == (120 if excess else 0)
    assert r["points"][0]["l1_w"] == pytest.approx((pv - remaining) / 3)


@pytest.mark.parametrize("rate", [0.5, 5])
def test_dispatch_integrates_delay_and_slope_from_rated_watts(rate):
    r = simulate(Case(loads_w=(1000 / 3,) * 3, mode="remote", gradient=rate))
    ramp = 13000 / (30000 * rate / 100)
    assert r["unabsorbed_s"] == pytest.approx(2 + ramp)
    assert r["unabsorbed_wh"] == pytest.approx(13000 * (2 + ramp / 2) / 3600)
    assert r["end_unabsorbed_w"] == 0
    assert r["peak_unabsorbed_w"] == pytest.approx(13000)


def test_temporary_limit_can_reintroduce_the_surplus():
    r = simulate(Case(loads_w=(1000 / 3,) * 3, mode="remote", gradient=5, release_s=90))
    assert r["points"][-1]["pv_w"] == 14000
    assert r["end_unabsorbed_w"] == pytest.approx(13000)
    assert r["unabsorbed_s"] == pytest.approx(2 + 13000 / 1500 + 30)
    assert r["unabsorbed_wh"] == pytest.approx(13000 * 32 / 3600)


def test_trip_waits_for_frequency_rise_and_then_for_relay():
    r = simulate(Case(loads_w=(1000 / 3,) * 3, mode="frequency", trip_delay_s=0.1))
    assert r["unabsorbed_s"] == pytest.approx(1.6)
    assert r["unabsorbed_wh"] == pytest.approx(13000 * 1.6 / 3600)
    assert r["points"][-1]["discharge_required_w"] == pytest.approx(1000)
    assert [p["pv_w"] for p in r["points"] if p["second"] == 1.6] == [14000, 0]


def test_frequency_curve_is_separate_from_remote_gradient_and_trip():
    r = simulate(Case(loads_w=(1000 / 3,) * 3, mode="frequency", derating="initial"))
    assert r["end_unabsorbed_w"] == pytest.approx(5720)
    assert r["unabsorbed_s"] == 120
    assert r["unabsorbed_wh"] == pytest.approx(
        (13000 * 0.2 + (13000 + 5720) * 1.3 / 2 + 5720 * 118.5) / 3600
    )
    assert simulate(Case(loads_w=(1000 / 3,) * 3, mode="frequency", derating="rated"))[
        "end_unabsorbed_w"
    ] == pytest.approx(13000)
    cut = simulate(
        Case(
            loads_w=(1000 / 3,) * 3,
            mode="frequency",
            derating="initial",
            trip_delay_s=0.1,
        )
    )
    assert cut["unabsorbed_wh"] == pytest.approx(
        (13000 * 0.2 + (13000 + 5720) * 1.3 / 2 + 5720 * 0.1) / 3600
    )


def test_default_total_loss_and_no_headroom_even_with_large_current_limits():
    r = simulate(Case(vebus_a=420, bms_a=320))
    assert r["peak_unabsorbed_w"] == 14000
    assert r["battery_charge_wh"] == 0
    assert r["unabsorbed_wh"] == pytest.approx(14000 / 30)
    assert r["peak_abs_phase_w"] == pytest.approx([14000 / 3] * 3)


def test_mppt_and_vebus_share_bms_limit_and_only_initial_capacity_is_credited():
    # The smaller VE.Bus limit allows 24 A of AC charging on top of 2 kW DC.
    r = simulate(Case(soc_pct=85, dc_v=50, bms_a=320, vebus_a=24, mppt_w=2000))
    assert r["points"][0]["charge_w"] == 3200
    assert r["peak_unabsorbed_w"] == pytest.approx(12800)
    # A 100 A BMS limit leaves just 3 kW for AC.
    r = simulate(Case(soc_pct=85, dc_v=50, bms_a=100, vebus_a=420, mppt_w=2000))
    assert r["peak_unabsorbed_w"] == pytest.approx(11000)
    assert simulate(Case(mppt_w=2000))["peak_unabsorbed_w"] == 16000


def test_battery_fills_between_events_then_no_more_charge():
    r = simulate(Case(pv_w=7680, soc_pct=99.9, bms_a=320, vebus_a=420))
    assert r["battery_charge_wh"] == pytest.approx(76.8)
    assert r["unabsorbed_s"] == pytest.approx(84)
    assert r["unabsorbed_wh"] == pytest.approx(7680 * 84 / 3600)


def test_finite_headroom_on_falling_power_and_bms_limit_kink():
    # 12 kW to zero in 8 s. Clip the first four seconds at 6 kW.
    options = dict(
        mode="remote", pv_w=12000, gradient=5, delay_s=0, bms_a=125, vebus_a=420
    )
    r = simulate(Case(soc_pct=50, **options))
    assert r["unabsorbed_wh"] == pytest.approx(12000 / 3600)
    assert r["unabsorbed_s"] == pytest.approx(4)
    # Room for only 33 kJ, reached exactly at 6 s.
    r = simulate(Case(soc_pct=100 - 33000 / (76800 * 36), **options))
    assert r["unabsorbed_s"] == pytest.approx(6)
    assert r["unabsorbed_wh"] == pytest.approx(15000 / 3600)
    assert r["battery_charge_wh"] == pytest.approx(33000 / 3600)


def test_island_allows_lossless_phase_transfer_but_flags_phase_output_limit():
    r = simulate(Case(pv_w=12000, loads_w=(10000, 1000, 1000)))
    assert r["peak_unabsorbed_w"] == 0
    assert r["peak_abs_phase_w"] == [6000, 3000, 3000]
    assert r["peak_above_continuous_w"] == 0
    overloaded = simulate(Case(pv_w=12000, loads_w=(14000, 0, 0)))
    assert overloaded["peak_above_continuous_w"] == 2000
    assert overloaded["peak_abs_phase_w"][0] == 10000


@pytest.mark.parametrize("mode", ["grid", "generator"])
def test_external_input_distinguishes_net_import_from_phase_backfeed(mode):
    r = simulate(Case(mode=mode, pv_w=12000, loads_w=(7000, 3000, 3000)))
    assert r["points"][0]["ac_input_w"] == 1000
    assert r["peak_backfeed_w"] == 2000
    assert r["backfeed_wh"] == pytest.approx(2000 / 30)
    assert r["peak_unabsorbed_w"] == 0


def test_end_before_response_and_early_release_and_zero_delay():
    r = simulate(Case(mode="remote", delay_s=5, seconds=1))
    assert r["unabsorbed_wh"] == pytest.approx(14000 / 3600)
    r = simulate(Case(mode="remote", gradient=5, delay_s=0, release_s=1, seconds=2))
    assert r["unabsorbed_wh"] == pytest.approx(26500 / 3600)
    r = simulate(Case(mode="frequency", trip_delay_s=0, seconds=1.5))
    assert r["unabsorbed_wh"] == pytest.approx(14000 * 1.5 / 3600)
    assert r["end_unabsorbed_w"] == 0


@pytest.mark.parametrize(
    "options",
    [
        {"pv_w": 14001},
        {"pv_w": -1},
        {"seconds": float("nan")},
        {"loads_w": (0, 0)},
        {"loads_w": (0, 0, -1)},
        {"loads_w": (1, 2, float("inf"))},
        {"soc_pct": 101},
        {"vebus_a": -1},
        {"mppt_w": -1},
        {"dc_v": 0},
        {"gradient": True},
        {"gradient": 0},
        {"rise_s": 0},
        {"mode": "remote", "release_s": 1},
        {"trip_delay_s": 0.1},
        {"mode": "grid", "derating": "initial"},
        {"mode": "live"},
    ],
)
def test_reject_invalid_scenarios(options):
    with pytest.raises(ValueError):
        Case(**options)


def cli(*args):
    return subprocess.run(
        [sys.executable, "-I", "-S", str(TOOLS / "simulate_ac_coupling.py"), *args],
        capture_output=True,
        text=True,
    )


def test_cli_is_standalone_and_csv_preserves_step():
    case = cli("--load-w", "1000")
    assert case.returncode == 0
    assert json.loads(case.stdout)["peak_unabsorbed_w"] == pytest.approx(13000)
    trace = cli("--mode", "frequency", "--trip-delay-s", "0.1", "--csv")
    rows = list(csv.DictReader(io.StringIO(trace.stdout)))
    assert [float(row["pv_w"]) for row in rows if float(row["second"]) == 1.6] == [
        14000,
        0,
    ]
    for args in [
        ("--mode", "grid", "--gradient", "5"),
        ("--pv-w", "nan"),
        ("--load-w", "1000", "--loads-w", "0", "0", "0"),
    ]:
        bad = cli(*args)
        assert bad.returncode == 2 and not bad.stdout


def test_fractional_trip_on_horizon_includes_the_disconnection():
    r = simulate(Case(mode="frequency", rise_s=0.2, trip_delay_s=0.1, seconds=0.3))
    assert r["end_unabsorbed_w"] == 0
    assert r["points"][-1]["second"] == 0.3
    assert r["unabsorbed_wh"] == pytest.approx(14000 * 0.3 / 3600)


def test_island_balance_includes_both_directions_and_charge_saturation():
    c = Case(
        mode="remote",
        gradient=5,
        loads_w=(4500, 1500, 300),
        release_s=50,
        soc_pct=99.95,
        bms_a=45,
        vebus_a=50,
        mppt_w=550,
    )
    r = simulate(c)
    for p in r["points"]:
        available = p["pv_w"] + c.mppt_w + p["discharge_required_w"]
        used = (
            sum(c.loads_w) - p["above_continuous_w"] + p["charge_w"] + p["unabsorbed_w"]
        )
        assert available == pytest.approx(used)
        assert 0 <= p["charge_w"] <= 45 * 48
    assert r["battery_charge_wh"] <= 76_800 * 0.0005 + 1e-8


def test_generator_backfeed_is_flagged_even_when_total_import_is_positive():
    r = simulate(Case(mode="generator", pv_w=12000, loads_w=(7000, 3000, 3000)))
    assert "generator-backfeed" in r["warnings"]
    assert "generator-backfeed" not in simulate(Case(mode="grid"))["warnings"]
