"""Paired virtual-day metrics and interruption boundaries."""

import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from replay_victron_shadow import Dynamics, replay  # noqa: E402
from shadow_daily import trial_windows  # noqa: E402
from simulate_shadow_stability import records  # noqa: E402


def report(rows, windows=(), rate=5):
    return replay(map(json.dumps, rows), 90, daily=Dynamics((rate,)), windows=windows)[
        "daily"
    ]


def test_independent_energy_sums_and_reached_cuts():
    day = report(records("imbalance", 40))
    assert day["grid_compared_s"] == 34
    assert day["span_s"] == 39
    assert sum(day["rows"].values()) == 40
    assert sum(day["interval_s"].values()) == 39
    total, phase = day["strategies"].values()
    for m in (total, phase):
        assert abs(sum(m["phase_export_by_line_wh"]) - m["phase_export_wh"]) < 0.0003
        assert m["commands"] == m["changes"] + m["renewals"]
        assert m["settled_cuts"] >= 1
        assert m["max_settling_s"] >= 3
    assert phase["additional_import_wh"] > total["additional_import_wh"]
    assert phase["phase_export_wh"] < total["phase_export_wh"]
    assert phase["max_settling_s"] > total["max_settling_s"]


def test_no_grid_time_or_false_latency_claim_for_night():
    rows = list(records("clouds", 40))
    for r in rows:
        r["pv"]["Ac/Power"] = 0
        r["shadow"]["Victron/State"] = "idle"
    day = report(rows)
    assert day["rows"] == {"idle": 40}
    for r in day["strategies"].values():
        assert r["commands"] == r["covered_s"] == 0
        assert r["max_settling_s"] is r["curtailed_wh"] is None
        assert r["phase_export_by_line_wh"] == [None] * 3


def test_missing_data_cannot_complete_a_cut_or_contribute_energy():
    rows = list(records("imbalance", 30))
    rows[8] = dict(version=1, timestamp=1008, error="bus-unavailable")
    del rows[13:24]
    day = report(rows, rate=0.5)
    assert day["interval_s"]["gap"] == 12
    assert day["rows"]["bus_unavailable"] == 1
    assert day["grid_compared_s"] < 12
    phase = day["strategies"]["per_phase"]
    assert phase["incomplete_cuts"] > 0
    assert phase["max_settling_s"] is None


def test_trial_intervals_skip_only_actual_takeovers(tmp_path):
    rows = list(records("clouds", 60))
    log = tmp_path / "controller.log"
    log.write_text('{"utc":1000,"wait":"T"}\n{"utc":1002,"final":{}}\n')
    assert trial_windows(tmp_path) == []
    log.write_text(
        "".join(
            json.dumps(e) + "\n"
            for e in [
                dict(utc=1000, wait="T"),
                dict(utc=1010, stable="T"),
                dict(utc=1011, worker="test"),
                dict(utc=1012, written=42019),
                dict(utc=1020, monitor=True),
                dict(utc=1045, stable="T"),
                dict(utc=1047, worker="test"),
            ]
        )
    )
    windows = trial_windows(tmp_path)
    assert windows == [(1010, 1020), (1045, None)]
    d = report(rows, windows)
    assert 26 <= d["rows"]["trial"] <= 30
    assert d["grid_compared_s"] < 30
    for m in d["strategies"].values():
        assert m["segments"] == 2


@pytest.mark.parametrize(
    "bad", ["", "{xx", '{"utc":10,"written":40126}', '{"utc":20}\n{"utc":10}']
)
def test_bad_trial_log_rejected(tmp_path, bad):
    (tmp_path / "controller.log").write_text(bad)
    with pytest.raises(ValueError):
        trial_windows(tmp_path)


def test_generator_is_counted_once_and_no_grid_energy_is_invented():
    rows = list(records("heat-pump", 40))
    for r in rows:
        r["shadow"].update(
            {"Victron/Source": 2, "Victron/ActiveInput": 0, "Victron/AcInput1": 2}
        )
    d = report(rows)
    for r in d["strategies"].values():
        assert r["covered_s"] == 0
        assert r["emergency_entries"] == {"generator-zero": 1}
        assert r["commands"] == 2


def test_gzip_day_cli(tmp_path):
    path = tmp_path / "data.jsonl.gz"
    rows = list(records("heat-pump", 60))
    with gzip.open(path, "wt") as stream:
        for r in rows:
            print(json.dumps(r), file=stream)
    result = subprocess.check_output(
        [
            sys.executable,
            "-IS",
            str(TOOLS / "replay_victron_shadow.py"),
            str(path),
            "--daily",
            "--gradients",
            "5",
            "--device-ttl",
            "90",
        ]
    )
    assert json.loads(result)["daily"] == report(rows)


def test_back_to_grid_requires_three_new_pairs_even_if_gx_refreshes():
    rows = list(records("imbalance", 55))
    for r in rows[:10]:
        r["shadow"].update(
            {"Victron/Source": 2, "Victron/ActiveInput": 0, "Victron/AcInput1": 2}
        )
    early = report(rows[:25])
    late = report(rows)
    for name, stats in late["strategies"].items():
        assert early["strategies"][name]["handoffs"] == 0
        assert stats["handoffs"] == 1
        assert stats["emergency_entries"]["generator-zero"] == 1
        assert stats["emergency_entries"]["grid-check"] == 1


def test_bms_loss_latches_before_return_to_healthy_grid():
    rows = list(records("imbalance", 60))
    for r in rows[10:20]:
        r["shadow"]["Victron/BatteryConnected"] = 0
    for d in report(rows)["strategies"].values():
        assert d["emergency_entries"]["unknown-zero"] == 1
        assert d["handoffs"] == 1


def test_daily_table_distinguishes_unknown_from_zero_and_flags_missing_log(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records("heat-pump", 5)))
    text = subprocess.check_output(
        [
            sys.executable,
            "-IS",
            str(TOOLS / "replay_victron_shadow.py"),
            str(path),
            "--daily",
            "--table",
        ],
        text=True,
    )
    assert "| Total | Per Phase |" in text
    assert "ліміту, с | — | — |" in text
    assert "Журнал тесту не надано" in text


def test_unknown_data_between_two_good_readings_resets_the_model():
    rows = list(records("imbalance", 40))
    rows[20]["shadow"]["State"] = "stale"
    result = report(rows)
    assert result["rows"]["unavailable"] == 1
    assert result["strategies"]["total"]["segments"] == 2
