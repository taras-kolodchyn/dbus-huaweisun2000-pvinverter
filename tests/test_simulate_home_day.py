"""Check household flows at the one-second boundary, before aggregation."""

import csv
from io import StringIO
from pathlib import Path
import sys

import pytest

from offline_cli import compare_isolated

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from simulate_home_day import Config, Input, compare, profile, samples  # noqa: E402

MODES = ("total", "per-phase")


def test_default_profile_covers_one_day_with_an_outage_and_heat_pump():
    count = offline = heat = 0
    peak = 0
    for point in profile(Config()):
        count += 1
        offline += not point.grid
        heat += point.vaillant_w
        peak = max(peak, point.available_w)
        assert 0 <= point.vaillant_w <= sum(point.loads)
    assert count == 86400
    assert 0 < offline < count
    assert heat > 0
    assert peak == 14000


def test_daily_totals_reconcile_with_quarter_hours_and_both_phase_directions():
    stream = StringIO()
    result = compare(Config(), csv.writer(stream), interval=900)
    rows = list(csv.DictReader(StringIO(stream.getvalue())))
    assert len(rows) == 2 * 96
    for mode, day in result["modes"].items():
        bins = [r for r in rows if r["mode"] == mode]
        assert len(bins) == 96
        assert bins[0]["start"] == "00:00:00" and bins[-1]["start"] == "23:45:00"
        assert (
            sum(r["grid_online"] == "0" for r in bins) * 900 == day["island_s"] == 1800
        )
        assert float(bins[-1]["soc_end_pct"]) == day["soc_end_pct"] == 80
        for metric in ("requests", "commands"):
            assert sum(int(r[metric]) for r in bins) == day[metric] > 0
        for power in (
            "load",
            "pv",
            "grid_import",
            "grid_export",
            "phase_export",
            "loss",
        ):
            kwh = sum(float(r[f"{power}_w"]) for r in bins) / 4000
            assert kwh == pytest.approx(day[f"{power}_kwh"], abs=2e-6)
        for r in bins:
            grid = sum(float(r[f"grid_l{i}_w"]) for i in (1, 2, 3))
            assert grid == pytest.approx(
                float(r["grid_import_w"]) - float(r["grid_export_w"]), abs=0.0003
            )
        assert sum(day["phase_exports_kwh"]) == pytest.approx(
            day["phase_export_kwh"], abs=2e-6
        )
        assert day["phase_import_kwh"] - day["phase_export_kwh"] == pytest.approx(
            day["grid_net_kwh"], abs=2e-6
        )
        assert day["pv_offline_kwh"] + day["pv_online_shortfall_kwh"] == pytest.approx(
            day["unused_pv_kwh"], abs=2e-6
        )
        assert day["excess_kwh"] == day["unmet_kwh"] == 0
    total, separate = (result["modes"][m] for m in MODES)
    for key in ("load_kwh", "vaillant_kwh", "available_kwh", "pv_offline_kwh"):
        assert total[key] == separate[key] > 0
    assert total["phase_export_without_sun_kwh"] > 0
    assert total["grid_net_kwh"] < separate["grid_net_kwh"]
    assert total["phase_export_kwh"] > separate["phase_export_kwh"]


def test_full_charge_latch_reopens_even_with_a_reserve_above_recharge_soc():
    cfg = Config(start_soc=100, reserve_soc=99.999, setpoint_w=0)
    rows = list(
        samples(cfg, "total", [Input((3000,) * 3, 0), Input((0,) * 3, 0, mppt_w=4000)])
    )
    assert rows[0].soc == pytest.approx(cfg.reserve_soc)
    assert rows[1].soc == pytest.approx(100)


def test_full_battery_under_asymmetric_and_balanced_loads():
    cfg = Config(start_soc=100, setpoint_w=0, discharge_w=0, charge_w=0)

    def settled(loads, mode):
        return list(samples(cfg, mode, [Input(loads, 14000)] * 180))[-1]

    total, individual = (settled((3000, 4000, 5000), mode) for mode in MODES)
    assert total.pv_w == 12000
    assert total.phases == pytest.approx((-1000, 0, 1000))
    assert individual.pv_w == 9000
    assert individual.phases == pytest.approx((0, 1000, 2000))
    for mode in MODES:
        balanced = settled((4000, 4000, 4000), mode)
        assert balanced.pv_w == 12000
        assert balanced.phases == pytest.approx((0, 0, 0))


@pytest.mark.parametrize("mode", MODES)
def test_energy_and_soc_balance_through_clouds_load_steps_and_reconnection(mode):
    cfg = Config(mppt_peak_w=2000, island_pv=True)
    points = (
        [Input((200, 2500, 500), 11000, mppt_w=1500)] * 100
        + [Input((1200, 1600, 4500), 100, mppt_w=100)] * 15
        + [Input((900, 1800, 700), 12000, grid=False, mppt_w=500)] * 30
        + [Input((1000, 1000, 1000), 0)] * 10
    )
    soc = cfg.start_soc
    charging = discharging = False
    for t, (p, s) in enumerate(zip(points, samples(cfg, mode, points), strict=True)):
        assert s.second == t
        assert 0 <= s.pv_w <= p.available_w
        assert 0 <= s.mppt_w <= p.mppt_w
        assert s.loss_w >= -1e-8
        assert -cfg.discharge_w <= s.battery_w <= cfg.charge_w
        assert s.pv_w + s.mppt_w + sum(s.phases) + s.unmet_w == pytest.approx(
            sum(p.loads) + s.battery_w + s.loss_w + s.excess_w, abs=1e-6
        )
        soc += s.battery_w * 100 / (76800 * 3600)
        assert s.soc == pytest.approx(soc, abs=1e-7)
        charging |= s.battery_w > 0
        discharging |= s.battery_w < 0
        if not p.grid:
            assert s.phases == (0, 0, 0)
        else:
            assert s.excess_w == s.unmet_w == 0
    assert charging and discharging


@pytest.mark.parametrize("mode", MODES)
def test_grid_reserve_limits_discharge_within_a_single_sample(mode):
    cfg = Config(start_soc=80.001, reserve_soc=80, setpoint_w=0)
    first, second = samples(cfg, mode, [Input((3000,) * 3, 0)] * 2)
    assert first.soc == pytest.approx(80)
    assert first.battery_w == pytest.approx(-0.768 * 3600)
    assert second.soc == pytest.approx(80)
    assert second.battery_w == pytest.approx(0, abs=1e-6)
    assert second.phases == pytest.approx((3000, 3000, 3000))


def test_mppt_cannot_overfill_the_last_fraction_of_a_wh():
    cfg = Config(start_soc=99.999, mppt_peak_w=3200, setpoint_w=0)
    daylight = Input((0, 0, 0), 0, mppt_w=3200)
    rows = list(samples(cfg, "total", [daylight] * 3))
    assert 0 < sum(s.mppt_w for s in rows) <= 0.768 * 3600 + 1e-6
    assert all(s.mppt_w == pytest.approx(s.battery_w) for s in rows)
    assert max(s.soc for s in rows) <= 100


def test_sudden_grid_connected_load_loss_preserves_the_transient():
    points = [Input((4000,) * 3, 12000)] * 120 + [Input((0, 0, 0), 12000)] * 120

    def exported_ws(gradient):
        cfg = Config(start_soc=100, discharge_w=0, setpoint_w=0, gradient=gradient)
        rows = list(samples(cfg, "total", points))[120:]
        assert sum(rows[0].phases) < 0
        assert rows[-1].pv_w == 0
        assert any(s.command_w == 0 for s in rows)
        return sum(max(0, -sum(s.phases)) for s in rows)

    assert exported_ws(0.5) > exported_ws(5) > 0


@pytest.mark.parametrize("mode", MODES)
def test_island_has_no_grid_supply_even_when_the_battery_cannot_discharge(mode):
    cfg = Config(discharge_w=0)
    point = Input((1000, 2000, 3000), 12000, grid=False)
    row = next(samples(cfg, mode, [point]))
    assert row.phases == (0, 0, 0)
    assert row.pv_w == row.battery_w == 0
    assert row.unmet_w == 6000


@pytest.mark.parametrize("mode", MODES)
def test_island_surplus_is_neither_exported_nor_stored_in_a_full_battery(mode):
    cfg = Config(start_soc=100, island_pv=True, setpoint_w=0, discharge_w=0)
    points = [Input((4000,) * 3, 12000)] * 120
    points.append(Input((0,) * 3, 12000, grid=False))
    row = list(samples(cfg, mode, points))[-1]
    assert row.phases == (0, 0, 0)
    assert row.soc == 100
    assert row.battery_w == row.unmet_w == 0
    assert row.excess_w == pytest.approx(row.pv_w)
    assert row.excess_w > 0


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--peak-w", "-1"),
        ("--start-soc", "101"),
        ("--gradient", "-1"),
        ("--efficiency", "0"),
        ("--efficiency", "nan"),
        ("--mppt-peak-w", "9000"),
        ("--recharge-soc", "100.1"),
        ("--device-ttl", "7"),
    ],
)
def test_invalid_cli_settings_fail_before_any_output(flag, value):
    result = compare_isolated("simulate_home_day.py", flag, value)
    assert result.returncode == 2
    assert "error:" in result.stderr and "unrecognized arguments" not in result.stderr
    assert not result.stdout


def test_unknown_modes_and_invalid_intervals_fail_before_sampling():
    from simulate_home_day import converters

    with pytest.raises(ValueError, match="per-phase"):
        next(samples(Config(), "sum", []))
    with pytest.raises(ValueError, match="seconds"):
        compare(Config(), interval=2)
    with pytest.raises(ValueError, match="priority"):
        converters((0, 0, 0), 0.95, 0, 0, 0, priority="grid")
