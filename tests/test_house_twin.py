"""Offline reconstruction and paired AC-Out home simulation."""

from pathlib import Path
import gzip
import json
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from simulate_shadow_stability import records  # noqa: E402


def capture(rows, windows=()):
    from house_profile import Capture

    profile = Capture(map(json.dumps, rows), windows)
    ticks = list(profile)
    return ticks, profile.report()


def upstream():
    for r in records("dual-mppt", 20):
        s = r["shadow"]
        s["Victron/Position"] = 2
        for i in (1, 2, 3):
            s[f"Victron/L{i}/OutputPower"] += 4000
            s[f"Victron/L{i}/InputPower"] += 4000
            s[f"L{i}/GridPower"] += 250
        s["GridPower"] += 750
        yield r


def test_ac_in_to_out_reconstruction_preserves_separate_loads():
    a, report = capture(upstream())
    b, _ = capture(records("dual-mppt", 20))
    assert a and len(a) == len(b) == report["compared_s"]
    assert a[0].loads == b[0].loads == (2700, 3200, 3000)
    assert a[0].outside == pytest.approx((250,) * 3)
    assert b[0].outside == pytest.approx((0,) * 3)
    assert a[0].mppt == 1000 and a[0].charge == 5000
    assert a[0].soc == 85 and a[0].position == 2
    assert report["span_s"] == 19 and report["short_of_day_s"] == 86381
    assert report["segments"] == 1


def test_never_bridge_bus_outage_or_clock_gap_or_trial():
    rows = list(records("imbalance", 100))
    rows[20] = dict(version=1, timestamp=1020, error="bus-unavailable")
    del rows[40:53]
    ticks, report = capture(rows, [(1070, 1080)])
    assert report["segments"] == 4
    assert report["excluded_s"]["gap"] == 14
    assert all(
        t.time not in range(1019, 1021)
        and not 1039 <= t.time < 1053
        and not 1069 <= t.time <= 1080
        for t in ticks
    )
    assert report["excluded_s"]["trial"] >= 10
    assert report["span_s"] == pytest.approx(
        sum(report["excluded_s"].values()) + len(ticks)
    )
    assert sum(t.start for t in ticks) == 4


@pytest.mark.parametrize(
    "key,value",
    [
        ("Victron/Mppt1/Connected", 0),
        ("Victron/Source", 240),
        ("Victron/Position", 0),
        ("Victron/Phases", 1),
        ("Victron/L2/OutputPower", None),
        ("Victron/L2/InputPower", None),
        ("Victron/BatteryConnected", 0),
        ("Victron/Soc", 101),
        ("Victron/LastUpdateTimestamp", 900),
        ("Victron/ActiveInput", 0),
        ("Victron/DynamicEssError", 3),
        ("Victron/State", "idle"),
        ("Victron/ChargeCurrentLimit", -1),
        ("Generation", None),
    ],
)
def test_unusable_samples_do_not_invent_a_day(key, value):
    rows = list(upstream())
    for r in rows:
        r["shadow"][key] = value
    ticks, report = capture(rows)
    assert not ticks and report["compared_s"] == 0


@pytest.mark.parametrize(
    "key,value", [("timestamp", 1000), ("version", 2), ("timestamp", float("inf"))]
)
def test_invalid_envelope_is_fatal(key, value):
    rows = list(upstream())
    rows[1][key] = value
    with pytest.raises(ValueError, match="line 2"):
        capture(rows)


def test_fractional_timestamps_and_no_extrapolation():
    rows = list(upstream())
    for i, r in enumerate(rows):
        r["timestamp"] += i * 0.04
    ticks, report = capture(rows)
    assert 0 < len(ticks) <= report["span_s"]
    assert len(ticks) + sum(report["excluded_s"].values()) == pytest.approx(
        report["span_s"]
    )
    assert ticks[-1].time + 1 <= rows[-1]["timestamp"] + 1e-6


def test_eight_runs_share_duration_and_balance():
    from house_twin import study

    ticks, report = capture(records("dual-mppt", 140))
    runs = study(ticks)
    assert set(runs) == {"total", "per_phase"}
    for policies in runs.values():
        assert set(policies) == {"baseline", "forecast", "reserve", "adaptive"}
        for r in policies.values():
            assert r["grid_s"] == report["compared_s"]
            assert r["soc_start"] == 85
            assert r["max_balance_error_w"] < 1e-5
            assert r["soc_end"] == pytest.approx(
                85 + (r["charge_wh"] - r["discharge_wh"]) / 768, abs=1e-4
            )
            assert r["charge_peak_w"] <= 5000 + 1e-6
            assert r["pv_wh"] + r["curtailed_wh"] == pytest.approx(
                r["pv_available_wh"], abs=0.001
            )


def test_synthetic_capacity_soc_and_island():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(i, (7000, 7000, 7000), 0, 0, 85, 14000, start=i == 0, grid=i != 14)
        for i in range(70)
    ]
    result = study(rows)["total"]["baseline"]
    assert result["grid_s"] == 69 and result["island_s"] == 1
    assert result["discharge_peak_w"] == pytest.approx(16000)
    assert result["unmet_wh"] > 0
    assert result["soc_end"] < 85


def test_no_soc_carry_across_unknown_window():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(i, (2000,) * 3, 0, 0, 85 if i < 10 else 20, 14000, start=i in (0, 10))
        for i in range(20)
    ]
    r = study(rows)["total"]["baseline"]
    assert r["segments"] == 2 and r["soc_end"] == 20
    assert r["discharge_wh"] < 17


def test_gzip_replay_readonly_and_no_overwrite(tmp_path):
    path = tmp_path / "samples.jsonl.gz"
    for r in upstream():
        with gzip.open(path, "at") as out:
            print(json.dumps(r), file=out)
    data = path.read_bytes()
    trace = tmp_path / "trace.jsonl"
    cmd = [
        sys.executable,
        "-IS",
        str(TOOLS / "house_twin.py"),
        str(path),
        "--trace",
        str(trace),
    ]
    report = json.loads(subprocess.check_output(cmd))
    assert report["input"]["compared_s"] > 0
    assert report["house"]["usable_wh"] == 72960
    assert len(trace.read_text().splitlines()) == report["input"]["compared_s"] * 8
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert path.read_bytes() == data
    path.write_bytes(data[:-5])
    assert subprocess.run(cmd[:-2], capture_output=True).returncode != 0


def test_regular_meter_rises_continue_after_recovery_window():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(t, (700,) * 3 if t < 210 else (3000,) * 3, 12000, 0, 85, 0, start=t == 0)
        for t in range(450)
    ]
    r = study(rows)["total"]["baseline"]
    # A cap stuck at the low morning load for the rest of the day is wrong.
    assert r["pv_wh"] > 450


def test_observed_import_energy_matches_eligible_seconds_and_totals():
    ticks, info = capture(upstream())
    v = info["observed_wh"]
    assert v["pv"] == pytest.approx(len(ticks) * 12000 / 3600, abs=1e-5)
    assert v["outside"] == pytest.approx(len(ticks) * 750 / 3600, abs=1e-5)
    assert v["loads"] == pytest.approx(len(ticks) * 8900 / 3600, abs=1e-5)
    assert v["grid_import"] - v["export"] == pytest.approx(
        sum(t.measured_grid for t in ticks) / 3600, abs=2e-5
    )
    assert v["charge"] == pytest.approx(5000 * len(ticks) / 3600, abs=1e-5)


def test_pv_disconnected_during_synthetic_outage_and_charge_capped():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(t, (500,) * 3, 14000, 4000, 85, 20000, grid=t < 10) for t in range(20)
    ]
    for group in study(rows).values():
        for r in group.values():
            assert r["pv_wh"] <= 14000 * 10 / 3600 + 1e-5
            assert r["island_pv_off_wh"] == pytest.approx(14000 * 10 / 3600, abs=1e-5)
            assert r["charge_peak_w"] <= 14000 + 1e-6


def test_continuous_feedback_needs_checked_supply():
    from simulate_dbus_power_limit import PowerLimitModel

    with pytest.raises(ValueError):
        PowerLimitModel(continuous_feedback=True)


def test_stale_capture_never_returns_fake_zero_consumption():
    from house_twin import study

    rows = list(upstream())
    for r in rows:
        r["shadow"]["Victron/State"] = "idle"
    ticks, report = capture(rows)
    assert report["observed_wh"] is None
    assert not study(ticks)["total"]["adaptive"]["available"]


def test_subsecond_inputs_never_advance_using_a_later_observation():
    rows = list(upstream())
    for i, r in enumerate(rows):
        r["timestamp"] += i * 0.03
        r["shadow"]["Victron/L1/OutputPower"] = i
    ticks, _ = capture(rows)
    assert len(ticks) > 5
    for p in ticks:
        assert rows[int(p.loads[0])]["timestamp"] <= p.time


def test_malformed_state_does_not_create_an_interval():
    rows = list(upstream())
    rows[10]["shadow"]["Victron/State"] = ""
    ticks, _ = capture(rows)
    assert all(x.time not in (1009, 1010) for x in ticks)


def test_no_virtual_phase_exchange_in_island():
    from house_twin import study
    from house_profile import Point

    for group in study(
        [Point(0, (1000, 500, 250), 12000, 0, 85, 14000, grid=False)]
    ).values():
        assert group["adaptive"]["unmet_wh"] == group["adaptive"]["excess_wh"] == 0


def test_partial_hours_keep_holes_and_sum_to_the_same_energy():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(t, (3000,) * 3, 12000, 1000, 85, 14000, start=t in (3598, 10800))
        for t in (3598, 3599, 3600, 10800)
    ]
    r = study(rows)["total"]["adaptive"]
    hours = r["hours"]
    assert [h["start_s"] for h in hours] == [0, 3600, 10800]
    assert [h["seconds"] for h in hours] == [2, 1, 1]
    for k in (
        "loads_wh",
        "pv_wh",
        "charge_wh",
        "export_wh",
        "grid_import_wh",
        "discharge_wh",
    ):
        assert sum(h[k] for h in hours) == pytest.approx(r[k], abs=0.00002)


def test_forecast_requires_stable_response_after_grid_return():
    from house_twin import study
    from house_profile import Point

    rows = [
        Point(t, (1800 if t <= 21 else 4500,) * 3, 14000, 0, 85, 0, grid=t >= 10)
        for t in range(120)
    ]
    fast = study(rows, gradient=5, delay=2)["total"]
    slow = study(rows, gradient=0.5, delay=2)["total"]
    assert fast["baseline"]["predictions"] == fast["reserve"]["predictions"] == 0
    for policy in ("forecast", "adaptive"):
        assert fast[policy]["predictions"] > 0
        assert slow[policy]["predictions"] == 0
        assert fast[policy]["discharge_wh"] < fast["baseline"]["discharge_wh"]


def test_conflicting_meter_pair_cannot_change_history():
    rows = list(upstream())
    rows[12]["shadow"]["Generation"] = 5000
    ticks, report = capture(rows)
    assert report["states"].get("pair-conflict") == 1
    assert not any(p.time in (1011, 1012) for p in ticks)


def test_import_checks_original_phase_sum_and_bms_floor():
    rows = list(upstream())
    for r in rows:
        r["shadow"]["Victron/Soc"] = 100
    ticks, _ = capture(rows)
    assert ticks and all(t.charge == 0 for t in ticks)
    for r in rows:
        r["shadow"]["L1/GridPower"] += 1000
    assert capture(rows)[0] == []


def test_single_phase_clipping_at_full_battery_in_island():
    from house_twin import study
    from house_profile import Point

    r = study([Point(0, (9500, 0, 0), 14000, 0, 100, 0, grid=False)])["total"][
        "adaptive"
    ]
    assert r["unmet_wh"] == pytest.approx(1500 / 3600, abs=1e-5)
    assert r["grid_import_wh"] == r["export_wh"] == r["pv_wh"] == 0
