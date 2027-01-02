"""Check the invariants of export, restart and recovery scenario reports."""

import csv
from io import StringIO
from itertools import product
import json
import sys

import pytest

from offline_cli import TOOLS, run_tool

sys.path.insert(0, str(TOOLS))
from ess_forecast import HORIZON, evaluate  # noqa: E402
from ess_response import calibration_trace  # noqa: E402
from stress_grid_return import violation  # noqa: E402


def test_loss_of_control_at_full_soc_leaves_the_whole_surplus_unabsorbed():
    result = json.loads(
        run_tool(
            "simulate_ac_emergency.py",
            "--source",
            "island",
            "--fault",
            "cerbo-bms",
            "--seconds",
            6,
            "--loads-w",
            0,
            0,
            0,
            "--trace",
        )
    )
    assert result["unabsorbed"]["wh"] == pytest.approx(14000 * 6 / 3600)
    assert result["final_soc"] == 100
    for row in result["trace"]:
        assert row["command_w"] is None and row["observed_limit_w"] is None
        assert row["battery_w"] == row["grid_export_w"] == 0
        assert row["unabsorbed_w"] == row["pv_w"] == 14000


@pytest.mark.parametrize("seconds", [5, 6])
def test_emergency_sweep_only_includes_reachable_faults(seconds):
    rows = json.loads(
        run_tool("simulate_ac_emergency.py", "--seconds", seconds, "--sweep")
    )
    cases = {(r["case"]["source"], r["case"]["fault"]) for r in rows}
    assert {s for s, f in cases if f == "meter-stale"} == {"grid"}
    assert (("generator", "cerbo") in cases) == (seconds > 5)
    assert len(cases) == len(rows) == (19 if seconds > 5 else 13)


def test_saved_worst_seed_reproduces_the_exact_trace(tmp_path):
    dest = tmp_path / "sweep"
    summary = json.loads(
        run_tool("stress_grid_return.py", "--cases", 6, "--save", dest)
    )
    assert summary == json.loads((dest / "summary.json").read_text())
    assert summary["cases"] == 6 and not summary["violations"]
    assert summary["worst_seeds"]
    for seed in summary["worst_seeds"]:
        saved = json.loads((dest / f"{seed}.json").read_text())
        assert saved == json.loads(
            run_tool("stress_grid_return.py", "--seed", seed, "--trace")
        )


@pytest.mark.parametrize(
    "change,reason",
    [
        (dict(observed=None), "without-readback-or-out-of-range"),
        (dict(command=30001), "without-readback-or-out-of-range"),
        (dict(pv_w=3000), "unsettled-rise"),
        (dict(command=4601), "baseline-bound"),
        (dict(forecast=dict(step_w=400)), "forecast-bound"),
        (dict(command=7001, forecast=dict(step_w=3001)), "forecast-bound"),
        (dict(fault="stale-meter"), "unprotected-source"),
    ],
)
def test_stress_audit_flags_unsafe_rises(change, reason):
    row = dict(
        command=4600,
        observed=4000,
        source="grid",
        evidence="valid",
        state="steady",
        pv_w=4000,
        forecast=None,
        cap=9000,
        request=9000,
    )
    assert violation(row) is None
    assert violation({**row, **change}) == reason


def test_grid_return_summaries_exclude_generator_intervals_from_export():
    results = json.loads(run_tool("simulate_grid_return.py", "--adaptive"))
    assert len(results) == 24
    for r in results:
        assert "rows" not in r
        assert r["events"]["generator"]["grid_seconds"] == 0
        assert r["events"]["generator"]["export_wh"] == 0
        assert sum(r["phase_export_wh"]) >= r["export_wh"] - 0.001


def test_faster_response_shortens_the_export_pulse_after_full_shed():
    rows = json.loads(run_tool("simulate_grid_return.py", "--full-shed"))
    times = {(r["mode"], r["rate"]): r["export_seconds"] for r in rows}
    for mode in (1, 2):
        assert 0 < times[mode, 5] < times[mode, 0.5]


def test_forecasts_are_compared_on_identical_scenarios():
    pairs = json.loads(run_tool("compare_power_forecast.py", "--adaptive"))
    assert {(p["mode"], p["rate"], p["delay_s"], p["shed"]) for p in pairs} == set(
        product((1, 2), (0.5, 5), (1, 2, 4), (False, True))
    )
    for pair in pairs:
        for policy in ("baseline", "forecast", "reserve", "adaptive"):
            data = pair[policy]
            assert data["grid_seconds"] == 90 and "rows" not in data
            prediction = data["prediction"]
            assert (
                prediction["scheduled"] * HORIZON
                == prediction["samples"] + prediction["excluded"]
            )
        assert pair["baseline"]["prediction"]["scheduled"] == 0


def test_synthetic_response_fits_both_directions_and_rejects_frozen_ac():
    results = json.loads(run_tool("ess_response.py", "--calibrate"))
    assert results["frozen_ac"] == {"no-response": 1}
    for rate in (0.5, 1, 2, 5):
        for direction in ("up", "down"):
            fit = results[str(rate)][direction]
            assert fit["confidence"] == "repeated"
            assert fit["pct_per_s"] == rate
            assert fit["w_per_s"] == 30000 * rate / 100


def test_report_needs_dynamic_evidence(tmp_path):
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(dict(scenario="step", trace=[])))
    assert not run_tool("ess_response.py", "--report", path, expected=2)
    path.write_text(json.dumps(dict(scenario="step", trace=calibration_trace(rate=2))))
    report = json.loads(run_tool("ess_response.py", "--report", path))
    assert report["directions"]["down"]["pct_per_s"] == 2


def test_loss_of_cerbo_distinguishes_prediction_from_observed_release():
    report = json.loads(run_tool("simulate_power_faults.py", "--sweep"))
    loss = next(r for r in report["link"] if r["fault"] == "cerbo-power-loss")
    assert loss["model_return_s"] == loss["last_online_s"] + loss["device_ttl_s"]
    assert loss["first_observed_return_s"] is None
    assert report["power_loss"]


def test_heat_pump_csv_accounts_for_renewals():
    output = run_tool("simulate_shadow_stability.py", "--scenario", "heat-pump")
    rows = list(csv.DictReader(StringIO(output)))
    assert {row["policy"] for row in rows} == {"guarded", "baseline"}
    for row in rows:
        assert row["scenario"] == "heat-pump"
        assert int(row["commands"]) == int(row["renewals"]) + int(row["changes"])
        assert float(row["phase_export_wh"]) >= float(row["net_export_wh"])


@pytest.mark.parametrize(
    "tool,args",
    [
        ("simulate_ac_emergency", ("--sweep", "--source", "grid")),
        ("simulate_ac_emergency", ("--source", "island", "--fault", "meter-stale")),
        ("simulate_grid_return", ("--full-shed", "--adaptive")),
        ("stress_grid_return", ("--cases", 0)),
        ("stress_grid_return", ("--trace", "--save", "unused")),
        ("simulate_dongle_latency", ("--compare", 0)),
        ("simulate_dongle_latency", ("--compare", 1, "--trace")),
        ("compare_ess_polling", ("--seeds", 0)),
    ],
)
def test_invalid_experiments_do_not_print_metrics(tool, args):
    assert not run_tool(tool + ".py", *args, expected=2)


@pytest.mark.parametrize(
    "interruption", [dict(t=13), dict(pv_w=None), dict(command=3000)]
)
def test_forecast_stops_at_a_gap_or_after_observing_a_new_command(interruption):
    rows = [
        dict(t=10, command=6000, forecast=dict(pv_w=[5800, 5900, 6000])),
        dict(t=11, pv_w=5750, command=None),
        dict(t=12, pv_w=5800, command=None),
        dict(t=13, pv_w=0, command=None),
    ]
    rows[2].update(interruption)
    result = evaluate(rows)
    if "command" in interruption:
        assert result == dict(
            scheduled=1, samples=2, excluded=1, mae_w=75, peak_error_w=100
        )
    else:
        assert result == dict(
            scheduled=1, samples=1, excluded=2, mae_w=50, peak_error_w=50
        )
