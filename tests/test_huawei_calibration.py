"""Synthetic copies, with independent controller and trial records."""

import csv
import io
import json
from pathlib import Path
import sys

import pytest

from test_analyze_ess_trial import INITIAL, cli, write
from test_analyze_timer_trial import trial as timer_trial

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from huawei_ramp import transition  # noqa: E402


def read(path):
    return json.loads(path.read_text())


def log(path, events):
    (path / "controller.log").write_text("\n".join(map(json.dumps, events)))


def events(path):
    return [
        json.loads(row) for row in (path / "controller.log").read_text().splitlines()
    ]


def pair(path, sparse=False):
    rows = []
    for leg, speed, utc in [("A", 500, 100), ("B", 5000, 200)]:
        write(
            path / f"{leg}.plan",
            dict(
                leg=leg,
                utc=utc,
                initial=INITIAL,
                baseline=6000,
                target=5400,
                speed=speed,
                serial="private-site",
            ),
        )
        # A actually moves at 100 W/s (nominal 150). B jumps between reads.
        points = [(1, 6000), (2, 6000), (9, 5400), (10, 5400)]
        if leg == "A" and not sparse:
            points[2:2] = [(t, 6000 - (t - 2) * 100) for t in range(3, 8)]
        samples = [[t - 0.05, t + 0.05, p, 512] for t, p in points]
        result = dict(
            baseline=6000,
            initial_W=6000,
            target=5400,
            gradient=speed,
            ack_s=0.2,
            samples=samples,
            after_W=[6000] * 3,
            recovered=True,
            end=utc + 60,
        )
        write(path / f"{leg}.result", result)
        write(path / f"{leg}.restored", dict(utc=utc + 50, verified=INITIAL))
        dispatch = utc + 20
        rows.append(dict(utc=utc - 1, leg=leg, samples_W=[6000] * 7))
        setup = [(42014, 1), *([(42017, 5000)] if leg == "B" else []), (42019, 10)]
        for i, (address, value) in enumerate(setup):
            rows.append(
                dict(utc=utc + 2 * i + 1, written=address, value=value, ack_s=0.2)
            )
        rows.append(
            dict(
                utc=dispatch - 1,
                leg=leg,
                prelimit=6000,
                baseline=6000,
                target=5400,
                readback={**INITIAL, "42014": 1, "42017": speed, "42019": 10},
            )
        )
        rows.append(dict(utc=dispatch + 0.2, written=40126, value=5400, ack_s=0.2))
        rows.append(dict(utc=dispatch + 0.8, leg=leg, limit=5400, at=0.8))
        rows.extend(dict(utc=dispatch + s[1], leg=leg, sample=s) for s in samples)
        rollback = [
            *([(42017, 500)] if leg == "B" else []),
            (40126, 30000),
            (42019, 0),
            (42014, 0),
        ]
        for i, (address, value) in enumerate(rollback):
            rows.append(
                dict(utc=dispatch + 12 + i, written=address, value=value, ack_s=0.2)
            )
        rows.append(dict(utc=utc + 50, leg=leg, restored=INITIAL))
        rows.append(
            dict(utc=utc + 60, leg=leg, after_W=result["after_W"], recovered=True)
        )
    log(path, rows)
    write(
        path / "summary.json", dict(state="compared", pending=[], restored=["A", "B"])
    )
    return path


def calibration(path):
    result = cli("calibrate_huawei.py", path)
    assert result.returncode == 0, result.stderr
    assert all(
        s not in result.stdout for s in ("private-site", "test-serial", str(path))
    )
    return json.loads(result.stdout)


def replay(path, *args):
    return cli("simulate_venus_ess.py", "--calibrate", path, *args)


def test_free_fit_recovers_non_nominal_down_ramp_and_preserves_unknowns(tmp_path):
    path = pair(tmp_path)
    before = {p: p.read_bytes() for p in path.iterdir()}
    report = calibration(path)
    assert report["issues"] == []
    a, b = report["legs"].values()
    assert a["ack_s"] == 0.2 and a["acceptance_window_s"] == [0, 0.2]
    assert a["first_limit_read_s"] == 0.8
    assert a["configured_pct_s"] == 0.5
    assert a["down"]["motion_window_s"] == [1.95, 3.05]
    assert a["down"]["fit"]["rate_W_s"] == pytest.approx(100)
    assert a["down"]["fit"]["delay_s"] == pytest.approx(2)
    assert a["down"]["nominal_delay_s"] is None
    assert a["up"]["fit"] is None and a["up"]["status"] == "untimed-recovery"
    assert b["down"]["status"] == "sparse" and b["down"]["fit"] is None
    assert report["timer"] is None
    assert before == {p: p.read_bytes() for p in path.iterdir()}


def test_sparse_data_only_supports_explicit_nominal_scenarios(tmp_path):
    path = pair(tmp_path, sparse=True)
    a = calibration(path)["legs"]["A"]
    # Start of the last flat read and end of the first reduced read.
    assert a["down"]["arrival_window_s"] == [1.95, 9.05]
    assert a["down"]["nominal_delay_s"] == pytest.approx([1.55, 5.45])
    for args in [(), ("--nominal-bound", "early"), ("--recovery-gradient", "0.5")]:
        failed = replay(path, "--leg", "A", *args)
        assert failed.returncode == 2 and not failed.stdout
    rows = []
    for bound in ["early", "late"]:
        run = replay(
            path, "--leg", "A", "--nominal-bound", bound, "--recovery-gradient", "0.5"
        )
        assert run.returncode == 0, run.stderr
        assert "nominal" in run.stderr and "private-site" not in run.stderr
        rows.append(list(csv.DictReader(io.StringIO(run.stdout))))
    assert float(rows[0][3]["model_power_watts"]) < float(
        rows[1][3]["model_power_watts"]
    )


def test_fitted_profile_used_once_without_ack_double_count(tmp_path):
    path = pair(tmp_path)
    run = replay(path, "--leg", "A", "--recovery-gradient", "1.0")
    assert run.returncode == 0, run.stderr
    rows = list(csv.DictReader(io.StringIO(run.stdout)))
    assert float(rows[3]["model_power_watts"]) == 11900
    assert float(rows[4]["model_power_watts"]) == 11800


@pytest.mark.parametrize(
    "extra",
    [
        ("--max-watts", "10000"),
        ("--gradient", "5"),
        ("--ack-delay", "1"),
        ("--response-delay", "0"),
        ("--readback-delay", "1"),
        ("--nominal-bound", "late"),
        ("--recovery-gradient", "nan"),
        ("--recovery-gradient", "0"),
    ],
)
def test_no_silent_parameter_overrides(tmp_path, extra):
    run = replay(pair(tmp_path), "--leg", "A", "--recovery-gradient", "1", *extra)
    assert run.returncode == 2 and not run.stdout


@pytest.mark.parametrize(
    "error",
    [
        "missing",
        "pending",
        "log",
        "serial",
        "ack",
        "write",
        "timing",
        "nonfinite",
        "state",
        "prelimit",
        "mixed",
        "after",
        "stray",
        "restore-time",
        "unstable",
        "summary",
    ],
)
def test_untrusted_pair_has_no_usable_leg_or_private_details(tmp_path, error):
    path = pair(tmp_path)
    rows = events(path)
    if error == "missing":
        (path / "B.restored").unlink()
    if error == "pending":
        write(
            path / "summary.json",
            dict(state="compared", pending=["B"], restored=["A", "B"]),
        )
    if error == "log":
        next(e for e in rows if "sample" in e)["sample"][2] += 1
    if error == "serial":
        p = path / "B.plan"
        write(p, dict(read(p), serial="different"))
    if error == "ack":
        next(e for e in rows if e.get("written") == 40126)["ack_s"] += 0.1
    if error == "write":
        rows.insert(6, dict(utc=120.9, written=40126, value=5300, ack_s=0.05))
    if error == "timing":
        next(e for e in rows if "sample" in e)["utc"] += 1.1
    if error == "nonfinite":
        p = path / "A.result"
        write(p, dict(read(p), ack_s=float("nan")))
    if error == "state":
        p = path / "B.result"
        data = read(p)
        data["samples"][1][3] = 999
        write(p, data)
    if error == "prelimit":
        next(e for e in rows if "prelimit" in e)["readback"]["42017"] = 5000
    if error == "mixed":
        write(path / "T.plan", {})
    if error == "after":
        next(e for e in rows if "after_W" in e)["after_W"][0] -= 1
    if error == "stray":
        rows.append(dict(utc=270, written=40126, value=4000, ack_s=0.1))
    if error == "restore-time":
        p = path / "B.restored"
        write(p, dict(read(p), utc=201))
    if error == "unstable":
        next(e for e in rows if "samples_W" in e)["samples_W"][0] -= 250
    if error == "summary":
        p = path / "summary.json"
        write(p, dict(read(p), result={"A": {"ack_s": 0.7}}))
    log(path, rows)
    report = calibration(path)
    assert report["issues"] and not report["legs"]
    run = replay(path, "--leg", "A", "--recovery-gradient", "1")
    assert run.returncode == 2 and not run.stdout and "Traceback" not in run.stderr


def test_timer_auto_return_supplies_independent_rise_rate(tmp_path):
    path = timer_trial(tmp_path)
    data = read(path / "T.result")
    rows = events(path)
    for i, e in enumerate(r for r in rows if "sample" in r):
        t = i + 1
        watts = (
            max(5400, 6000 - max(0, t - 2) * 100)
            if t < 90
            else min(6000, 5400 + max(0, t - 91) * 50)
        )
        e["sample"][2] = data["samples"][i][2] = watts
    write(path / "T.result", data)
    log(path, rows)
    report = calibration(path)
    assert report["timer"]["compatible"] == ["write"]
    assert report["timer"]["first_normal_interval_s"] == [88, 90.2]
    assert not report["timer"]["hardware_verified"]
    t = report["legs"]["T"]
    assert t["down"]["fit"]["rate_W_s"] == pytest.approx(100)
    assert t["up"]["fit"]["rate_W_s"] == pytest.approx(50)
    run = replay(path, "--leg", "T", "--retained-limit")
    assert run.returncode == 0, run.stderr
    rows = list(csv.DictReader(io.StringIO(run.stdout)))
    idx = next(i for i, r in enumerate(rows) if r["command_watts"] == "30000")
    assert (
        float(rows[idx + 1]["model_power_watts"])
        - float(rows[idx]["model_power_watts"])
        == 50
    )
    assert "90s" in run.stderr
    assert replay(path, "--leg", "T", "--recovery-gradient", "1").returncode == 2


def test_retained_limit_does_not_calibrate_an_expiry_or_a_rise(tmp_path):
    report = calibration(timer_trial(tmp_path, release=None))
    assert report["timer"]["compatible"] == ["read", "disconnect", "retain"]
    assert report["legs"]["T"]["up"]["fit"] is None


def test_gap_or_no_qualifying_generation_produces_no_parameters(tmp_path):
    write(tmp_path / "armed", dict(timer=90))
    write(tmp_path / "summary.json", dict(state="no qualifying generation"))
    log(tmp_path, [])
    assert calibration(tmp_path)["legs"] == {}
    report = calibration(timer_trial(tmp_path, gap=range(84, 95)))
    assert report["issues"] and not report["legs"]


@pytest.mark.parametrize(
    "powers,status",
    [
        ([6100, 5500, 5400, 5400], "outside-step"),
        ([6000, 5400, 5700, 5400, 5400], "unstable-target"),
        ([6000, 5600, 5900, 5400, 5400], "inconsistent-ramp"),
        ([6000, 5800, 5500, 5400], "incomplete"),
        ([6000, 5730, 5700, 5670, 5400, 5400], "wide-interval"),
    ],
)
def test_rejects_transients_and_poorly_constrained_slopes(powers, status):
    samples = [(i, i + 0.9, w, 512) for i, w in enumerate(powers)]
    down = transition(samples, 6000, 5400, 60, nominal=0.5)
    assert down["status"] == status
    assert down["fit"] is None


@pytest.mark.parametrize("rate", [75, 100, 150, 300, 750, 1500, 2400])
@pytest.mark.parametrize("sign", [-1, 1])
def test_delayed_irregular_reads_bracket_the_true_rate_and_onset(rate, sign):
    delay = 1.28
    samples = []
    for i in range(17):
        time = delay + (i - 2) * 100 / rate
        if time <= 0:
            continue
        observed = max(0, min(1200, (i - 2) * 100)) + (i % 5 - 2) * 9
        samples.append(
            (time - 0.008, time + (1 + i % 3) * 0.009, 12000 + sign * observed, 512)
        )
    step = transition(samples, 12000, 12000 + sign * 1200, 120)
    low, high = step["rate_bounds_W_s"]
    assert low <= rate <= high
    start, end = step["delay_bounds_s"]
    assert start <= delay <= end
    assert step["fit"]["rate_W_s"] == pytest.approx(rate, rel=0.08)
    assert start <= step["fit"]["delay_s"] <= end


def test_no_recovery_inference_from_cloudy_timer_trace(tmp_path):
    path = timer_trial(tmp_path, power_return=False)
    p = path / "T.result"
    write(p, dict(read(p), recovered=False, after_W=[5100] * 3))
    report = calibration(path)
    assert report["timer"]["timer_alignment"] == "consistent"
    t = report["legs"]["T"]
    assert t["up"]["fit"] is None and t["down"]["fit"] is None
    run = replay(
        path, "--leg", "T", "--nominal-bound", "late", "--recovery-gradient", "1"
    )
    assert run.returncode == 2 and not run.stdout


def test_explicit_simulated_timer_overrides_retention_without_changing_ramp(tmp_path):
    path = pair(tmp_path)
    options = ("--leg", "A", "--recovery-gradient", "1.0")
    default = replay(path, *options)
    expiry = replay(path, *options, "--device-ttl", "30")
    assert default.returncode == expiry.returncode == 0
    assert "retained" in default.stderr
    assert "Timer scenario 30s, assumed expiry" in expiry.stderr

    def early_power(run):
        return [
            float(r["model_power_watts"])
            for r in csv.DictReader(io.StringIO(run.stdout))
        ][:5]

    assert early_power(expiry) == early_power(default)
