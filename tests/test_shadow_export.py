"""Measured associations are not attribution of battery energy to the grid."""

import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from test_victron_trace import record  # noqa: E402


def frame(
    t,
    *,
    meter=None,
    gx=None,
    grid=-1461,
    pv=188,
    incoming=-1446,
    loads=1702,
    battery=-3510,
    position=2,
):
    d = record(t, meter)
    s = d["shadow"]
    s.update(GridPower=grid, Generation=pv)
    s["Victron/LastUpdateTimestamp"] = t if gx is None else gx
    s["Victron/Position"] = position
    s["Victron/BatteryPower"] = battery
    for i in range(1, 4):
        s[f"L{i}/GridPower"] = grid / 3
        s[f"Victron/L{i}/InputPower"] = incoming / 3
        s[f"Victron/L{i}/OutputPower"] = loads / 3
    return d


def scan(rows, windows=()):
    from shadow_export import analyze

    return analyze(map(json.dumps, rows), windows)


def test_frozen_meter_counted_once_selects_closest_gx_not_first():
    result = scan(
        [
            frame(100, gx=98, incoming=147),
            frame(101, meter=100, gx=100),
            frame(102, meter=100, gx=102, incoming=500),
        ]
    )
    assert result["meter_updates"] == 1
    assert result["above_huawei"] == 1
    (row,) = result["exports"]
    assert row["gx"] == 100 and row["grid_w"] == -1461
    assert row["excess_w"] == 1273 and row["residual_w"] == 173
    assert row["quattro_input_w"] == -1446
    assert "battery-discharge" in row["signals"]
    assert "mppt-active" in row["signals"]
    assert result["above_change_threshold"] == 1
    assert result["max_excess_without_reverse_w"] is None


def test_grid_sign_position_and_unattributed_excess():
    res = scan(
        [
            frame(100, grid=1200),
            frame(105, grid=-100, battery=500, position=1, incoming=-100),
            frame(110, grid=-400, battery=0, incoming=300),
        ]
    )
    assert res["meter_updates"] == 3 and res["above_huawei"] == 1
    first, second = res["exports"]
    assert first["residual_w"] == 0 and first["excess_w"] == 0
    assert "pv-covers-export" in first["signals"]
    assert "unexplained-residual" in second["signals"]
    assert res["max_excess_without_reverse_w"] == 212
    assert "battery-discharge" not in second["signals"]


def test_lag_needs_fresh_previous_and_next_meter():
    rows = [
        frame(100, grid=5, loads=3400),
        frame(105),
        frame(110, grid=-200, battery=-1520),
    ]
    r = scan(rows)["exports"][0]
    assert "load-drop" in r["signals"] and "delayed-response" in r["signals"]
    for excluded in ([(101, 103)], [(107, 109)]):
        assert "delayed-response" not in scan(rows, excluded)["exports"][0]["signals"]


def test_unmatched_clock_is_reported_separately():
    result = scan([frame(100, gx=97)])
    assert not result["exports"] and result["rejected"]["gx-skew"] == 1


def test_closed_trial_and_disagreement_cannot_be_replayed():
    result = scan(
        [
            frame(100),
            frame(101, meter=100, grid=-1900),
            frame(105),
            frame(106, meter=105),
        ],
        [(104, 105.5)],
    )
    assert not result["exports"]
    assert result["rejected"]["pair-conflict"] == 1


def test_gap_and_missing_status_break_continuity():
    lost = dict(timestamp=102, version=1, error="bus-unavailable")
    rows = [frame(100, loads=3200), lost, frame(105), frame(115)]
    assert "load-drop" not in scan(rows)["exports"][1]["signals"]
    assert scan(rows)["episodes"] == 3


def test_no_bad_timestamps():
    with pytest.raises(ValueError):
        scan([frame(105), frame(103)])


@pytest.mark.parametrize("name", ["shadow_export", "house_comparison"])
def test_local_reports_check_the_whole_gzip_stream(tmp_path, name):
    path = tmp_path / "recording.jsonl.gz"
    entries = [frame(t, meter=t - t % 5) for t in range(100, 116)]
    raw = gzip.compress("\n".join(map(json.dumps, entries)).encode())
    args = [sys.executable, "-IS", str(TOOLS / (name + ".py")), str(path)]
    path.write_bytes(raw)
    report = json.loads(subprocess.check_output(args))
    if name == "shadow_export":
        assert report["above_huawei"] == 4
    else:
        assert len(report["cases"]) == 16 and report["input"]["compared_s"] == 10
    path.write_bytes(raw[:-1])
    p = subprocess.run(args, capture_output=True)
    assert p.returncode == 2 and not p.stdout


def test_new_pair_needs_a_new_pv_poll_for_export_analysis():
    rows = [frame(100), frame(101)]
    for r in rows:
        t = r["timestamp"]
        r["shadow"].update(
            {
                "PvStartTimestamp": 100,
                "MeterTimestamp": t,
                "Victron/GxTimestamp": t,
                "Victron/PairTimestamp": t,
            }
        )
    result = scan(rows)
    assert result["above_huawei"] == 1
    assert result["rejected"] == {"pv-not-advanced": 1}


def test_meter_regression_cannot_be_counted_as_an_extra_export():
    result = scan([frame(100), frame(101, meter=99), frame(104)])
    assert result["rejected"] == {"meter-regression": 1}
    assert [r["above_episode"] for r in result["exports"]] == [1, 2]


def test_pv_and_gx_must_fit_even_if_meter_matches_both():
    row = frame(101, meter=100, gx=101)
    row["shadow"].update(
        {
            "PvStartTimestamp": 97,
            "MeterTimestamp": 100,
            "Victron/GxTimestamp": 101,
            "Victron/PairTimestamp": 100,
        }
    )
    assert scan([row])["rejected"] == {"source-skew": 1}
