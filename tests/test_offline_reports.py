"""Check reports against independent synthetic evidence, including failed runs."""

import json

import pytest

from offline_cli import run_tool
from test_analyze_timer_trial import trial, ORIGINAL, write
from test_timer_day import day, store_log


@pytest.mark.parametrize("release", [74, 90, 96, None])
def test_day_and_single_attempt_agree_on_release_and_rollback(tmp_path, release):
    root = day(tmp_path, release)
    report = json.loads(run_tool("analyze_timer_day.py", root))
    single = json.loads(run_tool("analyze_ess_trial.py", root / "attempt-3"))
    assert not report["issues"] and not single["issues"]
    leg = single["legs"]["T"]
    assert leg["verified_registers"] == ORIGINAL
    for key in ("first_normal_interval_s", "cerbo_release", "timer_alignment"):
        assert report[key] == leg[key]
    assert report["cerbo_release"] == (release is None)
    assert report["cap_intents"] == report["cap_writes"] == 1
    html = run_tool("analyze_timer_day.py", root, "--html")
    assert "<svg" in html and "test-serial" not in html


@pytest.mark.parametrize("file", ["closed.json", "T.retry", "T.restored"])
def test_incomplete_retry_chain_suppresses_the_day_chart(tmp_path, file):
    root = day(tmp_path)
    (root / "attempt-2" / file).unlink()
    report = json.loads(run_tool("analyze_timer_day.py", root))
    assert report["issues"] and "timeline" not in report
    assert report["timer_alignment"] == "inconclusive"
    assert "<svg" not in run_tool("analyze_timer_day.py", root, "--html")


def test_no_sun_does_not_prove_expiry_or_restoration(tmp_path):
    final = dict(
        attempts=[], state="no qualifying generation", utc=3, pending=[], restored=[]
    )
    write(tmp_path / "summary.json", final)
    store_log(tmp_path, [dict(utc=4, final=final)])
    report = json.loads(run_tool("analyze_timer_day.py", tmp_path))
    assert not report["issues"]
    assert report["registers_restored"] is None
    assert report["cap_writes"] == 0 and report["cerbo_release"] is None


@pytest.mark.parametrize("gap", [None, range(84, 94)])
def test_raw_log_and_daily_summary_distinguish_polling_gaps(tmp_path, gap):
    root = trial(tmp_path, gap=gap)
    report = json.loads(run_tool("analyze_timer_day.py", root))
    assert report["registers_restored"]
    assert report["timer_alignment"] == ("inconclusive" if gap else "consistent")
    assert bool(report["issues"]) == bool(gap)


@pytest.mark.parametrize(
    "tool", ["analyze_timer_day", "analyze_ess_trial", "calibrate_huawei"]
)
def test_missing_evidence_directory_never_produces_a_report(tmp_path, tool):
    assert not run_tool(tool + ".py", tmp_path / "absent", expected=2)


@pytest.mark.parametrize("language", ["uk", "en"])
def test_panel_is_offline_and_create_only(tmp_path, language):
    path = tmp_path / "panel.html"
    args = ("venus_control_panel.py", "--demo", language, "--output", path)
    run_tool(*args)
    html = path.read_text()
    assert f'lang="{language}"' in html and "default-src 'none'" in html
    assert "42019" in html and "<form" not in html and "<script" not in html
    run_tool(*args, expected=2)
    assert path.read_text() == html


def test_untrusted_snapshot_uses_fixed_vocabulary(tmp_path):
    src, dest = tmp_path / "input", tmp_path / "preview"
    args = ("venus_control_panel.py", "--snapshot", src, "--output", dest)
    write(src, dict(version=True, power_panel={}))
    run_tool(*args, expected=2)
    assert not dest.exists()
    write(
        src,
        dict(
            version=1,
            control_enabled=1,
            power_panel=dict(
                Language="en", Mode="PerPhase", Reasons="<script>", Position=True
            ),
        ),
    )
    run_tool(*args)
    text = dest.read_text()
    assert "conflict" in text and "unknown" in text
    assert "Per Phase" in text and "<script>" not in text
