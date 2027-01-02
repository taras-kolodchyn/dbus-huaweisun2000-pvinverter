"""Offline response, trace quality and stability checks with synthetic data."""

import csv
import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from replay_victron_shadow import Dynamics, replay  # noqa: E402
from shadow_dynamics import RiseGuard  # noqa: E402
from simulate_shadow_stability import compare, records  # noqa: E402


def run(rows, **kwargs):
    return replay(map(json.dumps, rows), dynamics=Dynamics(**kwargs))


def steady(count=12, mode=1):
    """Constant 12 kW PV, zero net exchange, 1 kW export on L1."""
    for row in records("imbalance", count):
        now = row["timestamp"]
        row["pv"]["Ac/Power"] = 12000
        shadow = row["shadow"]
        target = 11950 if mode == 1 else 8950
        shadow.update(
            {
                "Generation": 12000,
                "GridPower": 0,
                "LastUpdateTimestamp": now,
                "L1/GridPower": -1000,
                "L2/GridPower": 0,
                "L3/GridPower": 1000,
                "Victron/LastUpdateTimestamp": now,
                "Victron/Hub4Mode": mode,
                "Victron/Target": target,
                "Victron/Limit": target,
                "Victron/Reduction": 12000 - target,
            }
        )
        yield row


@pytest.mark.parametrize("mode", [1, 2])
def test_quality_checks_captured_mode_and_locates_wrong_limit(mode):
    rows = list(steady(8, mode))
    rows[4]["shadow"]["Victron/Limit"] -= 37
    q = run(rows)["quality"]
    assert q["live_estimate_s"] == 7
    assert q["comparable_s"] == 6
    assert q["matching_rows"] == 6 and q["comparable_rows"] == 7
    assert q["first_mismatch_timestamp"] == 1004
    assert q["mismatches"] == {"Limit": 1}
    assert q["max_error_w"] == {"Limit": 37}


def test_quality_distinguishes_missing_samples_meter_loss_and_freshness():
    rows = list(steady(10))
    for i in [2, 3]:
        rows[i]["shadow"].update(
            {
                "State": "stale",
                "LastUpdateTimestamp": None,
                "Victron/State": "meter-lost",
                "Victron/Reason": "stale",
            }
        )
    rows[5] = dict(timestamp=1005, version=1, error="bus-unavailable")
    rows[7]["pv"]["Diagnostics/LastUpdateTimestamp"] = 1005
    rows[8]["pv"]["Diagnostics/LastUpdateTimestamp"] = 1010
    rows += [dict(timestamp=1020, version=1, error="bus-unavailable")]
    q = run(rows)["quality"]
    assert q["gap_s"] == q["longest_without_estimate_s"] == 11
    assert q["live_reasons"]["meter-lost/stale"] == 2
    assert q["live_states"]["bus-unavailable"] == 2
    assert q["timing"]["meter_pair"]["missing"] == 4
    assert q["timing"]["pv"]["future"] == q["timing"]["pv"]["regressions"] == 1
    assert q["timing"]["pv"]["age_s"] == {"maximum": 2, "p95": 2}


def test_quality_no_bridge_across_outage_or_mode_change():
    rows = list(steady(8))
    rows[3] = dict(timestamp=1003, version=1, error="bus-unavailable")
    for row in rows[6:]:
        row["shadow"]["Victron/Hub4Mode"] = 2
    result = run(rows)
    q = result["quality"]
    assert q["live_estimate_s"] == 4 and q["longest_without_estimate_s"] == 2
    assert q["comparable_rows"] == 4
    assert q["comparable_s"] == 1
    for r in result["dynamics"]["grid"]["total"]:
        assert r["segments"] == 2
        assert r["covered_s"] == result["compared_s"] == 3


def test_guard_passes_reductions_and_does_not_chase_a_ramp():
    guard = RiseGuard(100)
    assert guard.filter(0, 3000, 9000, 12000) == 3000
    assert guard.filter(1, 0, 3000, 12000) == 0
    assert guard.filter(2, 9000, 3000, 5000) == 3000
    assert guard.filter(5, 9000, 3000, 3000) == 9000
    assert guard.filter(6, 3050, 3000, 3000) == 3000
    assert guard.filter(65, 3050, 3000, 3000) == 3000
    assert guard.filter(66, 3050, 3000, 3000) == 3050
    assert guard.filter(67, 3075, 3050, 3050) == 3050
    assert guard.filter(68, 3025, 3050, 3050) == 3025


def test_stable_small_rise_eventually_released_after_both_holds():
    rows = list(steady(110))
    for r in rows[2:]:
        r["shadow"]["GridPower"] = 50
        r["shadow"]["L2/GridPower"] = 50
    baseline, guarded = run(rows, gradients=(1,))["dynamics"]["grid"]["total"]
    assert guarded["guarded_requests"] == 60
    assert guarded["changes"] == baseline["changes"] == 2
    assert guarded["curtailed_wh"] > baseline["curtailed_wh"]


def test_energy_delay_and_phase_balance_at_one_second_boundaries():
    # At t=1 the second pair requests 8950 W. After a 2 s delay, a
    # 150 W/s ramp gives 0, 0, 0, 150, 300, 450 W lost over six intervals.
    result = run(steady(8), gradients=(0.5,), response_delay=2)
    m = result["dynamics"]["grid"]["per_phase"][0]
    assert m["covered_s"] == 6
    assert m["available_wh"] == 20
    assert m["curtailed_wh"] == m["additional_import_wh"] == m["net_import_wh"] == 0.25
    assert m["peak_phase_export_w"] == 1000 and m["peak_net_export_w"] == 0
    assert m["phase_export_wh"] == pytest.approx(5700 / 3600, abs=0.0001)
    quick = run(steady(8), gradients=(0.5,), response_delay=0.5)
    assert quick["dynamics"]["grid"]["per_phase"][0]["curtailed_wh"] > 0.25


def test_frequent_tightening_does_not_starve_delayed_response():
    rows = list(steady(12))
    for n, r in enumerate(rows):
        r["shadow"]["GridPower"] -= n * 150
        r["shadow"]["L1/GridPower"] -= n * 150
    r = run(rows, gradients=(0.5,), response_delay=3)["dynamics"]["grid"]["total"][0]
    assert r["changes"] == 11
    assert r["curtailed_wh"] > 0
    assert r["net_export_wh"] > 0


def test_missing_readback_blocks_proposals_and_eventually_expires():
    case = run(steady(24), readback_delay=5)["dynamics"]["grid"]["total"][0]
    assert case["commands"] == 1
    assert case["unconfirmed_s"] > 0 and case["expiries"] == 1


def test_ramp_is_bounded_by_solar_availability_and_preserves_grid_balance():
    result = run(records("clouds"))
    for mode in result["dynamics"]["grid"].values():
        assert {r["gradient_pct_s"] for r in mode} == {0.5, 1, 2, 5}
        for case in mode:
            net = case["net_import_wh"] - case["net_export_wh"]
            expected = (
                9300 * case["covered_s"] / 3600
                - case["available_wh"]
                + case["curtailed_wh"]
            )
            assert net == pytest.approx(expected, abs=0.0003)
            assert (
                0
                <= case["additional_import_wh"]
                <= case["curtailed_wh"]
                <= case["available_wh"]
            )
            assert case["phase_export_wh"] >= case["net_export_wh"]
            assert case["commands"] == case["renewals"] + case["changes"]


def test_no_grid_coverage_has_no_energy_estimate():
    rows = list(steady())
    for row in rows:
        row["shadow"].update(
            {
                "Victron/Source": 240,
                "Victron/ActiveInput": 240,
                "Victron/State": "island",
            }
        )
    result = run(rows)
    assert result["compared_s"] > 0
    for r in result["dynamics"]["grid"]["total"]:
        assert r["covered_s"] == r["commands"] == 0
        assert r["net_export_wh"] is None and r["peak_phase_export_w"] is None


def test_shed_and_irregular_ticks_preserve_elapsed_time():
    rows = list(steady())
    del rows[4:6]
    for r in rows[5:]:
        r["timestamp"] += 0.8
    d = replay(map(json.dumps, rows), pump_w=3000, dynamics=Dynamics())
    grid = d["dynamics"]["grid"]
    base = grid["total"][0]
    shed = grid["total_without_pump"][0]
    assert base["covered_s"] == shed["covered_s"] == d["compared_s"] == 10.8
    assert shed["peak_net_export_w"] == 3000
    assert shed["net_export_wh"] > base["net_export_wh"]


def test_guard_reduces_reversals_and_reports_renewals_separately():
    rows = list(compare(Dynamics(), 10, ["imbalance"]))
    for base, guarded in zip(rows[::2], rows[1::2]):
        assert base["reversals"] > guarded["reversals"] == 0
        assert base["output_reversals"] > guarded["output_reversals"]
        assert base["commands"] == guarded["commands"]
        assert base["renewals"] < guarded["renewals"]
        assert guarded["additional_import_wh"] >= base["additional_import_wh"]


@pytest.mark.parametrize(
    "options",
    [
        dict(gradients=()),
        dict(gradients=(0,)),
        dict(gradients=(1, 1.0)),
        dict(gradients=(float("nan"),)),
        dict(readback_delay=0),
        dict(deadband_w=-1),
        dict(response_delay=float("inf")),
        dict(response_delay=-1),
    ],
)
def test_invalid_dynamics(options):
    with pytest.raises(ValueError):
        Dynamics(**options)


def test_cli_gzip_members_corrupt_tail_and_plain_equivalence(tmp_path):
    args = [sys.executable, "-IS", str(TOOLS / "replay_victron_shadow.py")]
    raw = tmp_path / "trace.jsonl"
    zipped = tmp_path / "trace.jsonl.gz"
    data = [(json.dumps(r) + "\n").encode() for r in steady()]
    raw.write_bytes(b"".join(data))
    zipped.write_bytes(b"".join(map(gzip.compress, data)))
    options = ["--dynamics", "--gradients", "0.5", "5"]
    plain = subprocess.check_output([*args, raw, *options])
    assert plain == subprocess.check_output([*args, zipped, *options])
    zipped.write_bytes(zipped.read_bytes()[:-3])
    bad = subprocess.run([*args, zipped], capture_output=True)
    assert bad.returncode == 2 and not bad.stdout and b"Traceback" not in bad.stderr


def test_matrix_cli():
    data = subprocess.check_output(
        [sys.executable, "-IS", str(TOOLS / "simulate_shadow_stability.py")], text=True
    )
    cases = list(csv.DictReader(data.splitlines()))
    assert len(cases) == 64
    assert all(
        float(r["covered_s"]) == 294 and float(r["unconfirmed_s"]) == 0 for r in cases
    )
