import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "analyze_ess_trial.py"
ORIGINAL = {"40125": 1000, "40126": 30000, "42014": 0, "42017": 500, "42019": 0}
ACTIVE = {**ORIGINAL, "42014": 1, "42019": 90}


def write(path, value):
    path.write_text(json.dumps(value))


def analyze(path):
    run = subprocess.run(
        [sys.executable, "-I", "-S", str(TOOL), str(path)],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "test-serial" not in run.stdout
    return json.loads(run.stdout)


def trial(path, release=90, gap=None, power_return=True):
    """Create controller-formatted data. Times in the arrays start at dispatch."""
    events = []

    def log(t, **entry):
        events.append(dict(utc=110 + t, **entry))

    write(
        path / "T.plan",
        dict(
            leg="T",
            utc=100,
            initial=ORIGINAL,
            baseline=6000,
            target=5400,
            timer_s=90,
            speed=500,
            serial="test-serial",
        ),
    )
    for t, a, value in [(-8, 42014, 1), (-6, 42019, 90), (0, 40126, 5400)]:
        write(path / f"T.{a}", dict(addr=a, value=value, utc=110 + t))
        if a == 40126:
            log(-1, leg="T", prelimit=6000, readback=ACTIVE, baseline=6000, target=5400)
        log(t + 0.2, written=a, value=value, ack_s=0.2)
    samples, limits, configs = [], [], []
    for t in range(1, 121):
        if gap and t in gap:
            continue
        free = release is not None and t >= release
        watts = 6000 if t < 4 or (power_return and free) else 5400
        end = t if t == 120 else t - 0.1
        samples.append([t - 0.3, end, watts, 512 if free else 513])
        log(end, sample=samples[-1])
        if t % 2 == 0:
            limit = 30000 if free else 5400
            limits.append([t, t + 0.2, limit])
            log(t + 0.2, begin=t, at=t + 0.2, limit=limit)
        if t % 15 == 8:
            config = {"42014": 1, "42019": 90, "42017": 500, "40125": 1000, "42000": 0}
            configs.append([t + 0.4, config])
            log(t + 0.4, config=config, at=t + 0.4)
    write(
        path / "T.result",
        dict(
            ack_s=0.2,
            samples=samples,
            limits=limits,
            configs=configs,
            timer_s=90,
            gradient=500,
            baseline=6000,
            initial_W=6000,
            target=5400,
            end=258,
            after_W=[6000] * 3,
            recovered=True,
        ),
    )
    cur = {**ACTIVE, "40126": limits[-1][-1]}
    log(121, rollback_snapshot=cur.copy())
    for t, a in [(122, 40126), (124, 42019), (126, 42014)]:
        value = ORIGINAL[str(a)]
        if cur[str(a)] != value:
            log(t, rollback_intent=a, old=cur[str(a)], before=cur.copy())
            log(t + 0.2, written=a, value=value, ack_s=0.2)
            cur[str(a)] = value
    for t, delay in [(128, 0), (129, 1), (134, 5)]:
        log(t, checked_originals=ORIGINAL, delay_s=delay)
    log(135, leg="T", restored=ORIGINAL)
    write(path / "T.restored", dict(verified=ORIGINAL, utc=245))
    outcome = (
        "returned before rollback"
        if release is not None
        else "retained through observation"
    )
    write(
        path / "summary.json",
        dict(
            state="completed",
            pending=[],
            restored=["T"],
            result={"cap_outcome": outcome},
        ),
    )
    (path / "controller.log").write_text("\n".join(map(json.dumps, events)))
    return path


@pytest.mark.parametrize(
    "release,alignment",
    [(90, "consistent"), (70, "early"), (100, "late"), (None, "retained")],
)
def test_timer_reports_cap_timing_and_restoration_separately(
    tmp_path, release, alignment
):
    trial(tmp_path, release)
    original = {p: p.read_bytes() for p in tmp_path.iterdir()}
    report = analyze(tmp_path)
    assert not report["issues"] and not report["profiles"]
    leg = report["legs"]["T"]
    assert leg["timer_alignment"] == alignment
    assert leg["registers_restored"]
    assert leg["verified_registers"] == ORIGINAL
    assert leg["max_poll_gap_s"] == 1.1
    assert leg["cerbo_release"] == (release is None)
    if release is not None:
        assert report["observation"] == "returned before rollback"
        assert leg["first_normal_interval_s"] == [release - 2, release + 0.2]
    else:
        assert report["observation"] == "retained through observation"
        assert leg["first_normal_interval_s"] is None
    assert original == {p: p.read_bytes() for p in tmp_path.iterdir()}


def test_power_can_stay_low_after_normal_limit(tmp_path):
    file = trial(tmp_path, power_return=False) / "T.result"
    data = json.loads(file.read_text())
    data.update(after_W=[5100, 5000, 5050], recovered=False)
    write(file, data)
    report = analyze(tmp_path)
    assert report["observation"] == "returned before rollback"
    leg = report["legs"]["T"]
    assert leg["before_median_W"] == leg["after_median_W"] == 5400
    assert leg["registers_restored"] and not leg["baseline_returned"]


def test_gap_or_single_normal_read_withholds_timer_verdict(tmp_path):
    for opts in (dict(gap=range(84, 94)), dict(release=120)):
        report = analyze(trial(tmp_path, **opts))
        assert report["issues"] and report["observation"] == "inconclusive"
        assert report["legs"]["T"]["registers_restored"]


@pytest.mark.parametrize(
    "name,field,value",
    [
        ("T.40126", "value", 5500),
        ("T.42019", "utc", 300),
        ("T.plan", "timer_s", 10),
        ("T.result", "ack_s", float("nan")),
        ("T.result", "limits", [[0, 0.1, 30000]]),
        ("T.result", "configs", []),
        ("T.result", "samples", [[1, 2, 6000, 512]]),
        ("T.result", "after_W", [0, 0, 0]),
        (
            "summary.json",
            "result",
            {
                "cap_outcome": "returned before rollback",
                "first_normal_interval_s": [40, 42],
            },
        ),
        ("summary.json", "result", {"cap_outcome": "retained through observation"}),
        ("summary.json", "pending", ["T"]),
    ],
)
def test_unreliable_timer_evidence_never_confirms_expiry(tmp_path, name, field, value):
    file = trial(tmp_path) / name
    data = json.loads(file.read_text())
    data[field] = value
    write(file, data)
    report = analyze(tmp_path)
    assert report["issues"] and report["observation"] == "inconclusive"
    assert report["legs"]["T"]["timer_alignment"] == "inconclusive"
    if field == "pending":
        assert not report["legs"]["T"]["registers_restored"]


@pytest.mark.parametrize("register", list(ORIGINAL))
def test_verified_snapshot_must_match_all_five_originals(tmp_path, register):
    file = trial(tmp_path) / "T.restored"
    write(file, dict(utc=245, verified={**ORIGINAL, register: 42}))
    leg = analyze(tmp_path)["legs"]["T"]
    assert not leg["registers_restored"]
    assert leg["mismatched_registers"] == [register]


@pytest.mark.parametrize("missing", ["T.result", "T.40126", "controller.log"])
def test_missing_evidence_and_pending_trial(tmp_path, missing):
    write(tmp_path / "armed", dict(timer=90, observe=120))
    waiting = analyze(tmp_path)
    assert waiting["observation"] == "inconclusive"
    assert waiting["legs"]["T"]["registers_restored"] is None
    (trial(tmp_path) / missing).unlink()
    report = analyze(tmp_path)
    assert report["observation"] == "inconclusive" and report["issues"]


@pytest.mark.parametrize(
    "event", ["checked_originals", "rollback_snapshot", "config", "utc"]
)
def test_bad_controller_data_cannot_be_overridden_by_summary(tmp_path, event):
    file = trial(tmp_path) / "controller.log"
    events = [json.loads(line) for line in file.read_text().splitlines()]
    row = next(e for e in events if event in e)
    if event == "utc":
        row["utc"] = float("nan")
    else:
        row[event]["42019"] = 10
        if event == "config":
            result = tmp_path / "T.result"
            data = json.loads(result.read_text())
            data["configs"][0][1]["42019"] = 10
            write(result, data)
    file.write_text("\n".join(map(json.dumps, events)))
    report = analyze(tmp_path)
    assert report["observation"] == "inconclusive" and report["issues"]
    if event == "checked_originals":
        assert not report["legs"]["T"]["registers_restored"]


@pytest.mark.parametrize(
    "extra",
    [
        {"written": 40126, "value": 30000},
        {"rollback_intent": 40126},
        {"changed": 42019, "value": 0},
        {"sample": [1, 2, 5000, 512]},
        {"limit": 30000, "at": 89, "begin": 88.9},
    ],
)
def test_foreign_or_premature_rollback_cannot_appear_autonomous(tmp_path, extra):
    file = trial(tmp_path) / "controller.log"
    events = [json.loads(line) for line in file.read_text().splitlines()]
    events.append(dict(utc=199.5, **extra))
    events.sort(key=lambda row: row["utc"])
    file.write_text("\n".join(map(json.dumps, events)))
    report = analyze(tmp_path)
    assert report["issues"] and report["observation"] == "inconclusive"


@pytest.mark.parametrize(
    "release,status,remaining",
    [
        (90, "compatible", ["write"]),
        (None, "ambiguous", ["read", "disconnect", "retain"]),
        (70, "unexplained", []),
        (100, "unexplained", []),
    ],
)
def test_polling_hypothesis_selection(tmp_path, release, status, remaining):
    h = analyze(trial(tmp_path, release))["hypotheses"]
    assert h["status"] == status and h["compatible"] == remaining
    assert set(h["replay"]) == set(
        remaining or ["write", "read", "disconnect", "retain"]
    )
    assert h["hardware_verified"] is False


@pytest.mark.parametrize("bad", ["gap", "missing", "pending", "no-return-proof"])
def test_invalid_trial_never_excludes_models(tmp_path, bad):
    trial(
        tmp_path,
        120 if bad == "no-return-proof" else 90,
        gap=range(80, 94) if bad == "gap" else None,
    )
    if bad == "missing":
        (tmp_path / "T.restored").unlink()
    if bad == "pending":
        write(tmp_path / "summary.json", dict(state="waiting"))
    h = analyze(tmp_path)["hypotheses"]
    assert h["status"] == "inconclusive" and not h["excluded"]
    assert len(h["replay"]) == 4


@pytest.mark.parametrize("release,n", [(90, 6), (None, 18), (100, 24)])
def test_replay_uses_only_evidence_backed_modes(tmp_path, monkeypatch, release, n):
    monkeypatch.syspath_prepend(str(TOOL.parent))
    import simulate_dongle_timers as timers

    calls = []

    def capture(mode, case, ttl, target):
        calls.append((mode, case, ttl, target))
        return {"case": case}

    monkeypatch.setattr(timers, "measure", capture)
    out = timers.replay_trial(trial(tmp_path, release))
    assert len(out["cases"]) == len(set(calls)) == n
    assert {r[0] for r in calls} == set(out["hypotheses"]["replay"])
    assert {r[2:] for r in calls} == {(90, 5400)}


def test_pending_replay_has_no_assumed_timer(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(TOOL.parent))
    import simulate_dongle_timers as timers

    write(tmp_path / "armed", dict(timer=90))
    out = timers.replay_trial(tmp_path)
    assert out["cases"] == [] and out["issues"]
    assert out["hypotheses"]["status"] == "inconclusive"
