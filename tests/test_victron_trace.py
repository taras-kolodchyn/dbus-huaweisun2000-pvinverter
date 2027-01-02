import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import capture_shadow  # noqa: E402
from replay_victron_shadow import replay  # noqa: E402
from simulate_victron_shadow import gx_sample  # noqa: E402


def record(t, pair=None, **changes):
    gx = gx_sample(**changes)
    gx.update(LastUpdateTimestamp=t, Position=1, State="grid", Limit=1)
    shadow = {
        "State": "active",
        "Generation": 12000,
        "MaxPower": 30000,
        "DeviceStatus": 512,
        "LastUpdateTimestamp": t if pair is None else pair,
        "GridPower": 0,
        "L1/GridPower": -1000,
        "L2/GridPower": 0,
        "L3/GridPower": 1000,
        **{"Victron/" + k: v for k, v in gx.items()},
    }
    return dict(
        version=1,
        timestamp=t,
        pv={
            "Connected": 1,
            "Ac/Power": 12000,
            "Ac/MaxPower": 30000,
            "Ac/NumberOfPhases": 3,
            "Diagnostics/DeviceStatus": 512,
            "Diagnostics/LastUpdateTimestamp": t,
        },
        shadow=shadow,
    )


def test_capture_keeps_outages_and_omits_device_identifiers(monkeypatch):
    rec = record(100)
    root = {
        **rec["pv"],
        "Serial": "private",
        "Mgmt/Connection": "private",
        **{"Diagnostics/Shadow/" + k: v for k, v in rec["shadow"].items()},
    }
    root["Diagnostics/Shadow/Victron/Backfeed"] = []

    def missing():
        raise TimeoutError()

    monkeypatch.setattr(capture_shadow.time, "time", lambda: 100)
    sample = next(capture_shadow.extended_samples(lambda: root, 1))
    assert sample["shadow"]["Victron/Backfeed"] is None
    assert "private" not in json.dumps(sample)
    assert sample["shadow"]["Victron/Mppt2/Current"] == 40
    assert (
        next(capture_shadow.extended_samples(missing, 1))["error"] == "bus-unavailable"
    )
    with pytest.raises(ValueError):
        next(capture_shadow.extended_samples(lambda: {}, 1))


def test_extended_replay_recomputes_both_strategies_and_energy():
    trace = io.StringIO()
    result = replay(
        (json.dumps(record(t, t - t % 5)) for t in range(100, 166)),
        trace=trace,
        pump_w=3000,
    )
    rows = list(map(json.loads, trace.getvalue().splitlines()))
    assert rows[4]["total"]["State"] == "recovering"
    assert rows[5]["total"]["Limit"] == 11950
    assert rows[5]["per_phase"]["Limit"] == 8950
    assert rows[5]["total_without_pump"]["Limit"] == 8950
    assert rows[5]["per_phase_without_pump"]["Limit"] == 5950
    total = result["strategies"]["total"]
    assert total["covered_s"] == 60 and total["pv_wh"] == 200
    assert total["mppt_wh"] == 50 and total["mean_charge_budget_w"] == 13000
    assert total["battery_charge_wh"] == 50 and total["battery_discharge_wh"] == 0
    assert result["compared_s"] == 60
    assert sum(len(r["total"].get("Commands", [])) for r in rows) == total["commands"]
    assert total["commands"] == 13 and total["renewals"] == 12
    assert total["curtailed_wh"] == pytest.approx(50 / 60, abs=0.0001)
    assert result["extra_per_phase_wh"] == 50


def test_gaps_do_not_extend_a_limit_or_count_unobserved_energy():
    bad = record(104)
    bad["shadow"]["GridPower"] = 1000
    rows = [record(t) for t in (100, 101, 102)]
    rows += [dict(timestamp=103, version=1, error="bus-unavailable"), bad]
    rows += [record(t) for t in (105, 106, 107, 140, 141, 142)]
    result = replay(map(json.dumps, rows))
    assert result["gaps"] == 1
    total = result["strategies"]["total"]
    assert total["covered_s"] == 3
    assert total["states"] == {"unavailable": 2, "recovering": 3, "grid": 6}


def test_island_without_meter_and_generator_transfer():
    rows = []
    for t in range(100, 106):
        rec = record(
            t, Source=240 if t < 104 else 2, ActiveInput=240 if t < 104 else 0, Soc=100
        )
        rec["shadow"]["State"] = "read-error"
        rows.append(rec)
    trace = io.StringIO()
    replay(map(json.dumps, rows), trace=trace)
    outputs = [json.loads(line)["total"] for line in trace.getvalue().splitlines()]
    assert outputs[2]["Limit"] == 3000
    assert outputs[4]["Limit"] == 0 and outputs[4]["Commands"][0]["watts"] == 0


@pytest.mark.parametrize(
    "values",
    [
        [],
        ["{"],
        [json.dumps(record(100))] * 2,
        ['{"version":1,"timestamp":NaN}'],
        ['{"version":2,"timestamp":101}'],
    ],
)
def test_bad_capture_is_rejected(values):
    with pytest.raises(ValueError):
        replay(values)


def test_stale_pair_and_expired_gx():
    rows = [record(100), record(101), record(120, 101)]
    stale = record(121)
    stale["shadow"]["Victron/LastUpdateTimestamp"] = 100
    rows.append(stale)
    result = replay(map(json.dumps, rows))
    states = result["strategies"]["total"]["states"]
    assert states["unavailable"] == states["gx-unavailable"] == 1


def test_cli_offline_and_refuses_overwriting_input(tmp_path):
    path = tmp_path / "sample.jsonl"
    data = "".join(json.dumps(record(t)) + "\n" for t in range(100, 104))
    path.write_text(data)
    cmd = [
        sys.executable,
        "-I",
        "-S",
        str(ROOT / "tools/replay_victron_shadow.py"),
        str(path),
    ]
    first = subprocess.run(cmd, text=True, capture_output=True)
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["samples"] == 4
    assert (
        subprocess.run(cmd + ["--trace", str(path)], capture_output=True).returncode
        != 0
    )
    assert path.read_text() == data


@pytest.mark.parametrize(
    "field,value", [("MaxPower", 20000), ("L2/GridPower", None), ("GridPower", True)]
)
def test_invalid_pair_drops_limits_and_forces_fresh_qualification(field, value):
    rows = [record(t) for t in range(100, 105)]
    rows[2]["shadow"][field] = value
    trace = io.StringIO()
    replay(map(json.dumps, rows), trace=trace)
    decisions = list(map(json.loads, trace.getvalue().splitlines()))
    for mode in ("total", "per_phase"):
        before, bad, first, second = [entry[mode] for entry in decisions[1:]]
        assert before["State"] == second["State"] == "grid"
        assert bad["State"] == "unavailable" and not bad.get("Commands")
        assert first["State"] == "recovering" and first["Limit"] is None


@pytest.mark.parametrize("issue", ["outage-with-data", "invalid-gx"])
def test_inconsistent_capture_reports_exact_line_before_making_a_decision(issue):
    bad = record(101)
    if issue == "outage-with-data":
        bad["error"] = "bus-unavailable"
    else:
        bad["shadow"]["Victron/Soc"] = "100"
    trace = io.StringIO()
    with pytest.raises(ValueError, match="Invalid capture at line 2"):
        replay(map(json.dumps, [record(100), bad]), trace=trace)
    assert [
        json.loads(line)["timestamp"] for line in trace.getvalue().splitlines()
    ] == [100]


@pytest.mark.parametrize("ttl,renewals", [(10, 1), (90, 0)])
def test_generator_cut_with_missing_telemetry_does_not_assume_a_charge_budget(
    ttl, renewals
):
    missing = {
        "L3/OutputPower": None,
        "BatteryPower": None,
        "Mppt1/Current": None,
        "ChargeCurrentLimit": None,
    }
    rows = [record(t, Source=2, ActiveInput=0, **missing) for t in range(100, 110)]
    trace = io.StringIO()
    result = replay(map(json.dumps, rows), ttl=ttl, pump_w=3000, trace=trace)
    decisions = list(map(json.loads, trace.getvalue().splitlines()))
    for name, strategy in result["strategies"].items():
        assert strategy["states"] == {"generator": 10}
        assert strategy["renewals"] == renewals
        assert strategy["commands"] == 1 + renewals
        assert all(row[name]["Limit"] == 0 for row in decisions)
        assert strategy["curtailed_wh"] == strategy["pv_wh"] == 30
        assert strategy["mean_charge_budget_w"] is None
        assert strategy["zero_charge_budget_s"] == 0


def test_invalid_timer_rejected_even_before_reading_capture():
    with pytest.raises(ValueError, match="Invalid device timer"):
        replay([], ttl=7)
