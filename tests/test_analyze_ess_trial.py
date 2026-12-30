import csv
import io
import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
INITIAL = {"40125": 1000, "40126": 30000, "42014": 0, "42017": 500, "42019": 0}


def write(path, data):
    path.write_text(json.dumps(data))


@pytest.fixture
def trial(tmp_path):
    # Synthetic ramp from 6000 W to 5400 W. A starts at 1 s, B at 0.6 s.
    events = ["ignored diagnostic text"]
    for leg, speed, start, samples in [
        ("A", 500, 100, [(1, 6000), (2, 5850), (3, 5700), (5, 5400), (6, 5400)]),
        ("B", 5000, 200, [(0.6, 6000), (0.8, 5700), (1, 5400), (2, 5400)]),
    ]:
        plan = dict(
            leg=leg,
            utc=start,
            initial=INITIAL,
            baseline=6000,
            target=5400,
            speed=speed,
            serial="private-identity",
        )
        write(tmp_path / f"{leg}.plan", plan)
        write(tmp_path / f"{leg}.restored", dict(utc=start + 30, verified=INITIAL))
        write(
            tmp_path / f"{leg}.result",
            dict(
                baseline=6000,
                initial_W=6000,
                target=5400,
                gradient=speed,
                ack_s=0.2,
                recovered=True,
                after_W=[6000, 5999, 6000],
                end=start + 40,
                samples=[[round(t - 0.1, 2), t, w, 513] for t, w in samples],
            ),
        )
        events.append(json.dumps(dict(leg=leg, limit=5400, at=1.2)))
    (tmp_path / "controller.log").write_text("\n".join(events))
    write(
        tmp_path / "summary.json",
        dict(state="compared", pending=[], restored=["A", "B"]),
    )
    return tmp_path


def cli(tool, *args):
    return subprocess.run(
        [sys.executable, "-I", "-S", str(TOOLS / tool), *args],
        capture_output=True,
        text=True,
    )


def analyze(path):
    result = cli("analyze_ess_trial.py", path)
    assert result.returncode == 0, result.stderr
    assert "private-identity" not in result.stdout
    return json.loads(result.stdout)


def test_analyzer_separates_ack_readback_and_power_response(trial):
    files = {p: p.read_bytes() for p in trial.iterdir()}
    report = analyze(trial)
    assert report["observation"] == "B observed earlier"
    a, b = report["legs"].values()
    assert a["ack_s"] == 0.2
    assert a["first_limit_read_s"] == 1.2
    assert a["first_drop_s"] == 3
    assert a["observed_interval_s"] == [2.9, 5]
    assert b["observed_interval_s"] == [0.7, 1]
    assert a["registers_restored"] and b["registers_restored"]
    assert a["fit_rmse_W"] == 0
    assert report["profiles"]["A"] == {
        "gradient": 0.5,
        "response_delay": 1.0,
        "readback_delay": 2,
        "ack_delay": 0.2,
    }
    assert report["profiles"]["B"]["response_delay"] == 0.6
    assert files == {p: p.read_bytes() for p in trial.iterdir()}


@pytest.mark.parametrize("register", list(INITIAL))
def test_each_register_must_match_its_initial_value_before_using_a_trial(
    trial, register
):
    changed = dict(INITIAL)
    changed[register] += 1
    write(trial / "B.restored", dict(utc=230, verified=changed))
    report = analyze(trial)
    assert report["legs"]["B"]["mismatched_registers"] == [register]
    assert not report["legs"]["B"]["registers_restored"]
    assert report["observation"] == "inconclusive"
    assert not report["profiles"]


def test_overlapping_intervals_cannot_establish_a_winner(trial):
    path = trial / "A.result"
    a = json.loads(path.read_text())
    a["samples"] = [[0.5, 3, 6000, 512], [4, 5, 5400, 513], [5.2, 6, 5400, 513]]
    write(path, a)
    assert analyze(trial)["observation"] == "inconclusive"


def test_analyzer_does_not_export_a_poor_fit_or_hide_its_reason(trial):
    path = trial / "A.result"
    result = json.loads(path.read_text())
    result["samples"][1][2] = 6700
    write(path, result)
    report = analyze(trial)
    assert "A" not in report["profiles"]
    assert report["legs"]["A"]["fit_rmse_W"] > 60
    assert report["legs"]["A"]["profile_status"] == "poor fit"


def test_summary_disagreement_is_reported_without_copying_the_verdict(trial):
    path = trial / "summary.json"
    summary = json.loads(path.read_text())
    summary["result"] = {"observation": "A observed earlier"}
    write(path, summary)
    report = analyze(trial)
    assert report["issues"] and not report["profiles"]
    assert report["observation"] == "inconclusive"


def test_old_restore_marker_is_not_evidence_for_this_run(trial):
    write(trial / "A.restored", dict(utc=20, verified=INITIAL))
    report = analyze(trial)
    assert not report["legs"]["A"]["registers_restored"]
    assert not report["profiles"]


def test_missing_restore_keeps_raw_observations_but_never_calibrates(trial):
    (trial / "A.restored").unlink()
    report = analyze(trial)
    assert report["legs"]["A"]["first_limit_read_s"] == 1.2
    assert not report["legs"]["A"]["registers_restored"]
    assert not report["profiles"]


def test_no_measured_ramp_cannot_identify_the_response_delay(trial):
    path = trial / "B.result"
    b = json.loads(path.read_text())
    b["samples"] = [[1.0, 1.2, 5400, 513], [1.4, 1.6, 5400, 513]]
    write(path, b)
    report = analyze(trial)
    assert report["legs"]["B"]["profile_status"] == "unresolved ramp"
    assert "B" not in report["profiles"]


def test_early_limit_release_does_not_look_like_a_valid_ramp(trial):
    with (trial / "controller.log").open("a") as log:
        log.write('\n{"leg":"A","limit":30000,"at":2.2}\n')
    report = analyze(trial)
    assert not report["profiles"]
    assert report["observation"] == "inconclusive"


@pytest.mark.parametrize(
    "name,field,value",
    [
        ("A.result", "samples", [[1, 2, 5400, 512]]),
        ("B.result", "samples", [[1, 2, 5400, 512], [0.5, 0.7, 5400, 513]]),
        ("B.result", "samples", [[1, 2, 5400, 999], [3, 4, 5400, 513]]),
        ("B.result", "after_W", [6000, 5000, 6000]),
        ("B.plan", "serial", "another"),
        ("B.plan", "utc", 1200),
        ("A.result", "ack_s", float("nan")),
        ("summary.json", "pending", ["B"]),
        ("summary.json", "state", "aborted"),
    ],
)
def test_incomplete_or_inconsistent_pair_withholds_calibration(
    trial, name, field, value
):
    path = trial / name
    payload = json.loads(path.read_text())
    payload[field] = value
    write(path, payload)
    report = analyze(trial)
    assert report["observation"] == "inconclusive"
    assert report["issues"]
    assert not report["profiles"]


def test_missing_files_keep_partial_restore_evidence_without_a_comparison(trial):
    (trial / "B.result").unlink()
    (trial / "summary.json").write_text("{")
    report = analyze(trial)
    assert report["legs"]["A"]["first_drop_s"] == 3
    assert report["legs"]["B"]["registers_restored"]
    assert not report["profiles"]
    assert report["observation"] == "inconclusive"


def test_simulator_applies_only_verified_profiles(trial):
    args = ("simulate_venus_ess.py", "--trial", trial, "--leg", "A")
    result = cli(*args)
    assert result.returncode == 0, result.stderr
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows[1]["state"] == "confirming"
    assert float(rows[1]["model_power_watts"]) == 12000
    assert float(rows[2]["model_power_watts"]) == 11850
    (trial / "A.restored").unlink()
    result = cli(*args)
    assert result.returncode == 2 and not result.stdout
