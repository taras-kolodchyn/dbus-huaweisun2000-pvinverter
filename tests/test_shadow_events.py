"""Worst observed versus replayable Shadow windows. No site interfaces."""

from dataclasses import replace
import gzip
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/integration")]
from house_profile import Point, Capture, replay_window  # noqa: E402
from shadow_events import EVENTS, select, scores, scan  # noqa: E402
from simulate_shadow_stability import records  # noqa: E402
import replay_shadow_events as lab  # noqa: E402


def sample(t, **kw):
    return replace(
        Point(
            1000 + t,
            (1000,) * 3,
            2000,
            0,
            80,
            0,
            start=t == 0,
            measured_battery=0,
            pair_time=1000 + t,
        ),
        **kw,
    )


def test_scores_separate_limits_and_normal_discharge():
    a = sample(0, pv=5000)
    b = sample(
        5,
        pv=1000,
        mppt=100,
        loads=(500, 900, 1500),
        measured_battery=-2300,
        bms_charge_w=12000,
    )
    r = scores(b, a)
    assert r == pytest.approx(
        dict(
            load_drop_w=100,
            phase_spread_w=1000,
            pv_ramp_w_s=800,
            combined_solar_w=1100,
            extra_discharge_w=400,
            bms_derating_w=2000,
        )
    )
    assert not scores(sample(1, measured_battery=-900), None)
    assert not scores(sample(1, measured_battery=900), None)
    assert "bms_derating_w" not in scores(replace(b, bms_charge_w=15000, charge=0), a)


def test_rate_uses_pair_interval_not_callback_or_held_tick():
    a = sample(10, pv=3900, pair_time=1005)
    b = sample(11, pv=3000, pair_time=1011)
    assert scores(b, a)["pv_ramp_w_s"] == 150
    assert "pv_ramp_w_s" not in scores(replace(b, pair_time=a.pair_time), a)
    assert "combined_solar_w" not in scores(replace(b, pv=0, mppt=1000), a)


def test_largest_event_near_boundary_is_reported_separately():
    pts = [
        sample(i, loads=(5000 if i == 0 else 2000 if i == 10 else 1000, 1000, 1000))
        for i in range(25)
    ]
    report, windows = select(pts, 10, 10, ["load_drop_w"])
    r = report["events"]["load_drop_w"]
    assert r["status"] == "lower-replayable-peak"
    assert r["observed"]["score"] == 4000 and r["selected"]["score"] == 1000
    assert len(windows) == 1 and windows[0].points == pts[1:21]
    assert windows[0].ticks == {"load_drop_w": 10}
    assert report["eligible_windows"] == 6


@pytest.mark.parametrize(
    "change",
    [
        dict(start=True),
        dict(time=1050),
        dict(position=2),
        dict(target=20),
        dict(grid=False),
    ],
)
def test_never_join_discontinuous_windows(change):
    pts = [sample(i, mppt=900) for i in range(30)]
    pts[15] = replace(pts[15], **change)
    report, w = select(pts, 10, 10)
    assert not w
    assert report["events"]["combined_solar_w"]["status"] == "insufficient-context"
    assert report["events"]["load_drop_w"]["status"] == "not-observed"


def test_gap_cannot_manufacture_a_drop_or_ramp():
    pts = [
        sample(
            i,
            loads=(5000,) * 3 if i < 30 else (500,) * 3,
            pv=8000 if i < 30 else 500,
            start=i in (0, 30),
        )
        for i in range(60)
    ]
    r, w = select(pts, 10, 10)
    assert not w
    assert all(e["status"] == "not-observed" for e in r["events"].values())


def test_bms_longest_period_stops_at_segment_and_zero_allowed():
    pts = [
        sample(t, bms_charge_w=0 if t == 5 else 5200, start=t in (0, 30))
        for t in range(70)
    ]
    r, w = select(pts, 10, 10)
    assert (r["bms_periods"], r["bms_longest_s"], r["bms_limited_s"]) == (2, 40, 70)
    assert r["events"]["bms_derating_w"]["observed"]["score"] == 14000
    assert w[0].offset == 0


def test_overlaps_share_context_without_moving_events():
    pts = [
        sample(
            t,
            mppt=1000 if t == 20 else 0,
            measured_battery=-4000 if t == 27 else 0,
            bms_charge_w=0 if t == 42 else 15000,
        )
        for t in range(70)
    ]
    r, w = select(pts, 10, 10)
    assert len(w) == 1 and w[0].points == pts[10:52]
    assert w[0].ticks == dict(
        combined_solar_w=10, extra_discharge_w=17, bms_derating_w=32
    )
    assert r["seconds_per_mode"] == 42


def test_same_scores_use_first_complete_window_with_supported_initial_soc():
    r, w = select(
        [sample(t, mppt=500, soc=10 if t < 4 else 81) for t in range(30)], 10, 10
    )
    assert w[0].offset == 4 and r["windows"][0]["start_soc"] == 81


@pytest.mark.parametrize(
    "pre,post", [(0, 20), (10, 9), (301, 12), (True, 100), (12, 10.5)]
)
def test_invalid_context_rejected(pre, post):
    with pytest.raises(ValueError):
        select([], pre, post)


def test_gzip_members_and_trial_windows_match_manual_selection(tmp_path):
    lines = [json.dumps(r) + "\n" for r in records("heat-pump", 200)]
    path = tmp_path / "capture.jsonl.gz"
    path.write_bytes(
        b"".join(
            gzip.compress("".join(lines[i : i + 20]).encode())
            for i in range(0, 200, 20)
        )
    )
    (tmp_path / "controller.log").write_text(
        '{"utc":1065,"worker":"test"}\n{"utc":1090,"monitor":true}\n'
    )
    args = SimpleNamespace(
        capture=path, trial_dir=tmp_path, before=15, after=10, event=["load_drop_w"]
    )
    r, w = scan(args)
    assert r["input"]["trial_windows"] == 1 and r["input"]["excluded_s"]["trial"] > 0
    assert len(w) == 1 and w[0].segment == 2
    win = w[0]
    assert win.points == replay_window(
        Capture(lines, [(1065, 1090)]), win.segment, win.offset, len(win.points)
    )
    assert win.points[win.ticks["load_drop_w"]].time == 1146
    assert r["events"]["load_drop_w"]["selected"]["score"] == 9000


def test_invalid_trailer_aborts_before_replay(tmp_path):
    path = tmp_path / "corrupt.jsonl"
    path.write_text(
        "".join(json.dumps(r) + "\n" for r in records("dual-mppt", 100)) + "{"
    )
    p = subprocess.run(
        [sys.executable, "-IS", str(ROOT / "tools/shadow_events.py"), str(path)],
        capture_output=True,
        text=True,
    )
    assert p.returncode != 0 and not p.stdout and "line 101" in p.stderr


def test_replay_uses_identical_guarded_windows_in_both_modes(monkeypatch):
    points = [
        sample(t, mppt=500 if t == 15 else 0, measured_battery=-3000 if t == 15 else 0)
        for t in range(40)
    ]
    r, w = select(points, 10, 10, EVENTS)
    calls = []

    def fake(pts, mode, policy, gradient, floor, guard_owner):
        assert guard_owner and pts == points[5:25]
        calls.append(mode)
        return dict(
            mode=mode,
            rows=[
                dict(
                    time=p.time,
                    source="grid",
                    grid_w=(-100,) * 3,
                    battery_w=-360 if p.time >= 1015 else 0,
                    pv_w=p.pv,
                    observed=p.pv - 100,
                    mppt_w=p.mppt,
                    command=None,
                    state="charge-cut",
                    ownership="confirming",
                )
                for p in pts
            ],
            requests=[
                dict(accepted=True, tick=3 if mode == 1 else 9),
                dict(accepted=False, tick=14, watts=700),
            ],
        )

    monkeypatch.setattr(lab, "check", fake)
    result = lab.replay(r, w)
    assert calls == [1, 2]
    for run in result["replay"]:
        assert "rows" not in run and run["accepted_requests"] == 1
        assert run["rejected_requests"] == [
            dict(tick=14, watts=700, state="charge-cut", ownership="confirming")
        ]
        e = run["events"]["extra_discharge_w"]
        assert e["pre_event_over_limit_w"] == 100
        assert e["request_before_event"] == (run["mode"] == 1)
        assert e["before"]["discharge_wh"] == 0 and e["after"]["discharge_wh"] == 1
        assert e["recorded_discharge_wh"] == pytest.approx(3000 / 3600)
    assert not result["replay"][1]["events"]["combined_solar_w"]["request_before_event"]


def test_empty_replay_does_not_start_a_controller(monkeypatch):
    monkeypatch.setattr(
        lab, "check", lambda *a, **kw: pytest.fail("unexpected lab run")
    )
    assert lab.replay(*select([]))["replay"] == []


def test_scanner_keeps_raw_bms_distinct_from_vebus_budget():
    rows = list(records("dual-mppt", 130))
    for row in rows:
        row["shadow"]["Victron/ChargeCurrentLimit"] = 320
        row["shadow"]["Victron/VebusChargeCurrentLimit"] = 0
    profile = Capture(map(json.dumps, rows))
    r, windows = select(profile)
    assert windows and r["bms_limited_s"] == 0
    assert r["events"]["bms_derating_w"]["status"] == "not-observed"
    p = windows[0].points[0]
    assert p.charge == p.mppt and p.bms_charge_w == 16000


def test_open_trial_excludes_remainder(tmp_path):
    path = tmp_path / "recording.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in records("clouds", 170)))
    (tmp_path / "controller.log").write_text('{"utc":1030,"worker":"test"}\n')
    args = SimpleNamespace(
        capture=path, trial_dir=tmp_path, before=15, after=30, event=None
    )
    report, windows = scan(args)
    assert report["input"]["excluded_s"]["trial"] >= 139 and not windows


def test_truncated_gzip_does_not_publish_partial_results(tmp_path):
    path = tmp_path / "day.jsonl.gz"
    data = "".join(json.dumps(r) + "\n" for r in records("heat-pump", 170)).encode()
    path.write_bytes(gzip.compress(data)[:-6])
    p = subprocess.run(
        [sys.executable, "-IS", str(ROOT / "tools/shadow_events.py"), str(path)],
        capture_output=True,
        text=True,
    )
    assert p.returncode != 0 and not p.stdout


def test_bad_replay_timeline_fails_instead_of_comparing_shifted_samples(monkeypatch):
    pts = [sample(t, mppt=900) for t in range(30)]
    monkeypatch.setattr(lab, "check", lambda *a, **kw: dict(rows=[dict(time=1)] * 20))
    with pytest.raises(ValueError, match="timeline"):
        lab.replay(*select(pts, 10, 10))


def test_mixed_measured_and_missing_battery_does_not_create_false_peak():
    rows = [sample(i, measured_battery=None) for i in range(25)]
    report, windows = select(rows, 10, 10, ["extra_discharge_w"])
    assert not windows and report["events"]["extra_discharge_w"]["observed"] is None
