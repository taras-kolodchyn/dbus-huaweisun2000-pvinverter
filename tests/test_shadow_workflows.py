"""Follow synthetic measurements from a stub bus through the offline tools."""

import csv
import gzip
from io import StringIO
import json
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from offline_cli import TOOLS, run_tool
from test_venus_preflight import snapshot
from test_victron_trace import record

sys.path.insert(0, str(TOOLS))
from simulate_shadow_stability import records  # noqa: E402


@pytest.fixture
def bus(monkeypatch):
    item = Mock()
    adapter = Mock()
    adapter.get_object.return_value = item
    dbus = SimpleNamespace(
        SystemBus=lambda: adapter,
        DBusException=OSError,
        Interface=lambda proxy, interface: proxy,
    )
    monkeypatch.setitem(sys.modules, "dbus", dbus)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    return item


def test_capture_and_replay_preserve_sign_and_clear_meter_only_limits(
    bus, tmp_path, monkeypatch
):
    monkeypatch.setattr(time, "time", lambda: 1001)
    data = record(1000)["shadow"]
    data.update(Generation=10000, GridPower=-3000)
    data.update({"L1/GridPower": -2000, "L2/GridPower": -1000, "L3/GridPower": 0})
    bus.GetValue.return_value = data
    csv_data = run_tool("capture_shadow.py")
    bus.GetValue.assert_called_once_with()
    capture = tmp_path / "input.csv"
    capture.write_text(csv_data + "1001,,,,150,50,50,50\n")
    rows = list(csv.DictReader(StringIO(run_tool("replay_shadow.py", capture))))
    a, b = rows
    assert float(a["GridPower"]) == -3000
    assert a["Total/Limit"] == "7000" and a["PerPhase/Limit"] == "4000"
    assert b["State"] == "meter-only" and float(b["GridPower"]) == 150
    assert b["Total/Limit"] == b["PerPhase/Limit"] == ""


def test_extended_capture_resumes_after_outage_without_copying_previous_data(
    bus, monkeypatch
):
    monkeypatch.setattr(time, "time", lambda: 999 + bus.GetValue.call_count)
    root = {"Diagnostics/Shadow/Victron/State": "grid", "Ac/Power": 5000}
    bus.GetValue.side_effect = [root, OSError(), {**root, "Ac/Power": float("nan")}]
    data = run_tool("capture_shadow.py", "--extended", "--samples", 3)
    first, outage, last = map(json.loads, data.splitlines())
    assert first["pv"]["Ac/Power"] == 5000
    assert outage == dict(version=1, timestamp=1001, error="bus-unavailable")
    assert last["timestamp"] == 1002 and last["pv"]["Ac/Power"] is None
    assert bus.GetValue.call_count == 3


@pytest.mark.parametrize("args", [(), ("--extended",)])
def test_empty_capture_does_not_poll(bus, args):
    assert not run_tool("capture_shadow.py", *args, "--samples", 0, expected=2)
    bus.GetValue.assert_not_called()


@pytest.mark.parametrize(
    "input_data",
    [
        "timestamp,grid_w\n",
        "timestamp,pv_w,max_w,device_status,grid_w,l1_w,l2_w,l3_w\n",
    ],
)
def test_bad_or_header_only_input_does_not_emit_limits(monkeypatch, input_data):
    monkeypatch.setattr(sys, "stdin", StringIO(input_data))
    assert not run_tool("replay_shadow.py", expected=2)


def write_records(path, stream):
    payload = "".join(json.dumps(r) + "\n" for r in stream).encode()
    path.write_bytes(gzip.compress(payload) if path.suffix == ".gz" else payload)
    return path


@pytest.fixture
def heat_pump(tmp_path):
    # Two 20 s load drops. Paired measurements every 5 s, live PV every second.
    return write_records(tmp_path / "heat.jsonl.gz", records("heat-pump", 100))


def test_daily_table_matches_json_and_identifies_incomplete_coverage(heat_pump):
    args = ("replay_victron_shadow.py", heat_pump, "--daily")
    day = json.loads(run_tool(*args))["daily"]
    table = run_tool(*args, "--table")
    assert day["span_s"] == 99 and day["short_of_24h_s"] == 86400 - 99
    assert day["grid_compared_s"] == 94
    total, per_phase = (day["strategies"][k] for k in ("total", "per_phase"))
    assert total["covered_s"] == per_phase["covered_s"] == 94
    assert "| Total | Per Phase |" in table
    assert (
        f'| Команди Modbus | {total["commands"]} | {per_phase["commands"]} |' in table
    )
    assert "Перетин не перевірено" in table


def test_dynamic_trace_has_one_row_per_live_sample_and_is_create_only(
    heat_pump, tmp_path
):
    trace = tmp_path / "trace.jsonl"
    args = (
        "replay_victron_shadow.py",
        heat_pump,
        "--dynamics",
        "--gradients",
        0.5,
        5,
        "--pump-w",
        3000,
        "--trace",
        trace,
    )
    report = json.loads(run_tool(*args))
    assert report["assumed_pump_w"] == 3000
    assert report["quality"]["timing"]["meter_pair"]["updates"] == 20
    original = trace.read_text()
    assert [json.loads(line)["timestamp"] for line in original.splitlines()] == list(
        range(1000, 1100)
    )
    assert not run_tool(*args, expected=2)
    assert trace.read_text() == original


@pytest.mark.parametrize(
    "args",
    [
        ("--table",),
        ("--daily", "--dynamics"),
        ("--daily", "--gradients", 1, 5),
        ("--gradients", 5),
        ("--pump-w", -1),
    ],
)
def test_replay_rejects_mixed_experiments(heat_pump, args):
    assert not run_tool("replay_victron_shadow.py", heat_pump, *args, expected=2)


def test_house_models_use_the_same_observations_and_account_for_missed_export(
    heat_pump, tmp_path
):
    trace = tmp_path / "trace"
    report = json.loads(
        run_tool(
            "house_twin.py",
            heat_pump,
            "--anticipate",
            "--priority",
            "ac",
            "--trace",
            trace,
        )
    )
    comparison = json.loads(run_tool("house_comparison.py", heat_pump))
    source = report["input"]
    assert source["priority"] == "ac"
    assert source["observed_wh"] == comparison["input"]["observed_wh"]
    rows = list(map(json.loads, trace.read_text().splitlines()))
    assert len({r["time"] for r in rows}) == source["compared_s"] == 94
    assert all(0 <= r["pv_w"] <= r["available_w"] for r in rows)
    assert {r["mode"] for r in rows} == {1, 2}
    fit = comparison["rolling"]
    assert fit["max_balance_error_w"] < 1e-6
    assert fit["missed_export_wh"] > 0
    assert fit["matched_export_wh"] + fit["missed_export_wh"] == pytest.approx(
        source["observed_wh"]["export"]
    )


def test_pump_drop_produces_two_export_episodes_without_multiplying_cached_pairs(
    heat_pump,
):
    summary = json.loads(run_tool("shadow_export.py", heat_pump))
    events = json.loads(
        run_tool("shadow_events.py", heat_pump, "--before", 10, "--after", 10)
    )
    assert summary["meter_updates"] == 20
    assert summary["export_updates"] == 8 and summary["episodes"] == 2
    assert events["events"]["load_drop_w"]["observed"]["score"] == 9000
    assert events["input"]["samples"] == 100


def test_two_identical_short_captures_do_not_qualify_as_complete_days(
    heat_pump, tmp_path
):
    plain = write_records(tmp_path / "heat", records("heat-pump", 100))
    r = json.loads(run_tool("compare_shadow_days.py", plain, heat_pump))
    assert r["current"] == r["previous"]
    assert r["comparison"]["delta_coverage_pp"] == 0
    assert r["comparison"]["verdict"] == "insufficient-data"


def test_calibration_requires_later_independent_validation(tmp_path):
    a = write_records(tmp_path / "training", (record(t) for t in range(100, 120)))
    b = write_records(tmp_path / "validation.gz", (record(t) for t in range(200, 225)))
    run = ("calibrate_house.py", a, "--validate")
    out = json.loads(run_tool(*run, b))
    assert out["input"]["samples"] == 20
    assert out["validation_input"]["samples"] == 25
    assert not run_tool(*run, a, expected=2)
    assert not run_tool(
        "calibrate_house.py", a, "--validation-trial-dir", tmp_path, expected=2
    )


@pytest.mark.parametrize(
    "tool",
    [
        "replay_victron_shadow",
        "shadow_events",
        "house_twin",
        "house_comparison",
        "shadow_export",
        "calibrate_house",
        "compare_shadow_days",
    ],
)
def test_truncated_gzip_never_yields_a_complete_report(heat_pump, tool):
    heat_pump.write_bytes(heat_pump.read_bytes()[:-4])
    inputs = [heat_pump] * (2 if tool == "compare_shadow_days" else 1)
    assert not run_tool(tool + ".py", *inputs, expected=2)


def test_upgrade_preflight_does_not_infer_permissions_from_telemetry(heat_pump):
    report = json.loads(run_tool("venus_preflight.py", "--shadow", heat_pump))
    assert report["coverage"]["samples"] == 100
    assert report["monitoring"] != "pass"
    assert report["control_authorized"] is False


def test_upgrade_preflight_reports_regression_from_stored_snapshot(tmp_path):
    old, new = tmp_path / "before", tmp_path / "after"
    data = snapshot()
    old.write_text(json.dumps(data))
    new.write_text(json.dumps({**data, "control_enabled": 1}))
    r = json.loads(run_tool("venus_preflight.py", "--before", old, "--snapshot", new))
    assert r["changes"]["control_enabled"] == dict(before=0, after=1)
    assert r["regressions"] and r["monitoring"] == "review"
    assert not r["control_authorized"]


@pytest.mark.parametrize(
    "data", [dict(version=True), dict(version=1, shadow=dict(shadow=[]))]
)
def test_preflight_rejects_malformed_version_and_fields(tmp_path, data):
    path = tmp_path / "snapshot"
    path.write_text(json.dumps(data))
    assert not run_tool("venus_preflight.py", "--snapshot", path, expected=2)
