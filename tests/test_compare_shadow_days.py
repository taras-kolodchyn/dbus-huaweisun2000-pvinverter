"""A high match rate must not hide missing telemetry or reused pairs."""

import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_shadow_clock import timed
from test_victron_trace import record


def rows(start=100, n=30, precise=True):
    for i in range(n):
        t = start + i
        pair = t - i % 5
        r = timed(t + 0.9, pair, pair + 0.5, t + 0.25) if precise else record(t, pair)
        r["shadow"].update(
            {"Victron/Target": 11950, "Victron/Limit": 11950, "Victron/Reduction": 50}
        )
        yield r


def report(records, windows=()):
    from compare_shadow_days import summarize

    return summarize(map(json.dumps, records), windows)


def test_fractional_age_and_skew_use_first_observation_not_held_rows():
    s = report(rows())
    assert s["precision"]["pairs"] == 6 and s["precision"]["reused_rows"] == 24
    assert s["precision"]["span_s"]["maximum"] == 0.5
    assert s["precision"]["over_3s"] == 0
    assert s["quality"]["matching_rows"] == s["quality"]["comparable_rows"] == 25
    assert s["activity"]["generating"]["gx"]["updates"] == 30
    assert s["activity"]["generating"]["gx"]["age_s"]["p95"] == 0.65
    assert s["generating_s"] == 29
    assert s["coverage_pct"] == pytest.approx(100 * 24 / 29, abs=0.01)


def test_repeated_poll_cannot_raise_or_change_the_generation():
    seq = list(rows())
    seq[6]["shadow"]["Victron/Limit"] += 1
    seq[7]["shadow"]["Generation"] -= 50
    r = report(seq)
    assert r["precision"]["raises_on_reuse"] == 1
    assert r["precision"]["conflicting_rows"] == 1
    assert r["quality"]["mismatches"]["Limit"] == 1


def test_trial_rows_and_cached_observations_excluded_and_reported():
    seq = list(rows())
    seq[11] = dict(timestamp=111.9, version=1, error="bus-unavailable")
    r = report(seq, [(110, 112)])
    assert r["trial"]["rows"] == 5 and r["trial"]["outages"] == 1
    assert r["trial"]["overlap_s"] == 2
    assert r["trial"]["cached_rows"] == 3
    # Five before the takeover and ten after the new pair warms up.
    assert r["quality"]["comparable_rows"] == 15
    assert r["quality"]["live_states"].get("bus-unavailable", 0) == 0


def test_unknown_clocks_and_night_do_not_pass():
    from compare_shadow_days import compare

    a = report(rows(100, 30, False))
    assert a["precision"]["legacy_rows"] == 30
    assert a["precision"]["span_s"] is None
    dark = list(rows(200))
    for r in dark:
        r["pv"]["Ac/Power"] = 0
        r["shadow"].update({"Victron/State": "idle", "State": "idle"})
    b = report(dark)
    assert b["activity"]["idle"]["pv"]["updates"] == 30
    assert b["match_pct"] is None and b["coverage_pct"] is None
    c = compare(a, b)
    assert c["verdict"] == "insufficient-data"
    assert c["delta_mismatch_rows"]["Limit"] is None
    assert c["delta_unclassified_stale"] is None


def test_losing_coverage_vetoes_apparent_success():
    from compare_shadow_days import compare

    a = report(rows())
    damaged = list(rows(200))
    damaged[12] = dict(version=1, timestamp=212.9, error="bus-unavailable")
    b = report(damaged)
    assert b["match_pct"] == 100
    assert not compare(a, b)["checks"]["coverage_preserved"]
    assert compare(a, a)["verdict"] == "insufficient-data"


@pytest.mark.parametrize(
    "corrupt", ["torn", "skew", "sequence", "bad-version", "empty"]
)
def test_distinguish_unavailable_pairs_from_damaged_capture(corrupt):
    seq = list(rows())
    if corrupt == "torn":
        del seq[5]["shadow"]["MeterTimestamp"]
        assert report(seq)["precision"]["invalid_rows"] == 1
    elif corrupt == "skew":
        seq[5]["shadow"]["Victron/GxTimestamp"] = 101.5
        seq[5]["shadow"]["Victron/LastUpdateTimestamp"] = 101
        assert report(seq)["precision"]["over_3s"] == 1
    else:
        if corrupt == "sequence":
            seq.reverse()
        if corrupt == "bad-version":
            seq[0]["version"] = 2
        with pytest.raises(ValueError):
            report([] if corrupt == "empty" else seq)


def test_cli_reads_gzip_and_does_not_pass_a_short_copy(tmp_path):
    tool = Path(__file__).resolve().parents[1] / "tools/compare_shadow_days.py"
    args = [sys.executable, "-IS", str(tool)]
    for i in [100, 200]:
        f = tmp_path / f"{i}.gz"
        f.write_bytes(gzip.compress("\n".join(map(json.dumps, rows(i))).encode()))
        args.append(str(f))
    data = json.loads(subprocess.check_output(args))
    assert data["comparison"]["verdict"] == "insufficient-data"
    f.write_bytes(f.read_bytes()[:-3])
    p = subprocess.run(args, capture_output=True)
    assert p.returncode == 2 and not p.stdout


def test_two_qualified_windows_require_all_checks_and_have_distinct_outcomes():
    from compare_shadow_days import compare

    a, b = report(rows(n=600)), report(rows(100000, n=600))
    for day in (a, b):
        day.update(span_s=86400, end=day["start"] + 86400, rows=86400)
    assert compare(a, b)["verdict"] == "pass"
    b["quality"]["stale_reasons"]["unclassified"] = 1
    assert compare(a, b)["verdict"] == "review"
    b["quality"]["stale_reasons"].clear()
    b["quality"]["mismatches"]["Limit"] = 1
    assert compare(a, b)["verdict"] == "review"
    b["trial"]["open"] = True
    assert compare(a, b)["verdict"] == "insufficient-data"


def test_entire_capture_in_trial_and_capture_gap_are_not_operating_time():
    r = report(rows(), [(90, None)])
    assert r["quality"] is None and r["trial"]["rows"] == 30
    seq = list(rows()) + list(rows(150))
    assert report(seq)["generating_s"] == 58


def test_stale_meter_from_takeover_cannot_be_used_for_quality():
    seq = list(rows())
    seq[13]["shadow"].update({"State": "stale", "PairIssue": "meter-expired"})
    result = report(seq, [(110, 112)])
    assert result["trial"]["cached_rows"] == 3
    assert result["quality"]["stale_reasons"] == {}


def test_no_positive_result_for_mostly_missing_days():
    from compare_shadow_days import compare

    a = report([*rows(), *rows(86500, n=1)])
    b = report([*rows(100000), *rows(186400, n=1)])
    assert a["span_s"] == 86400
    assert compare(a, b)["verdict"] == "insufficient-data"


def test_daily_delta_separates_each_output_and_unclassified_stale():
    from compare_shadow_days import compare

    a = report(rows())
    changed = list(rows(500))
    changed[6]["shadow"]["Victron/Reduction"] += 1
    changed[16]["shadow"]["Victron/Target"] -= 2
    changed[-1]["shadow"]["State"] = "stale"
    b = report(changed)
    c = compare(a, b)
    assert c["delta_mismatch_rows"] == dict(Limit=0, Target=1, Reduction=1)
    assert c["delta_unclassified_stale"] == 1
    assert not c["checks"]["no_reduction_mismatch"]


def test_short_active_burst_does_not_qualify_a_whole_day():
    from compare_shadow_days import compare

    a, b = report(rows(n=600)), report(rows(100000, n=600))
    for s in (a, b):
        s.update(span_s=86400, rows=86400, end=s["start"] + 86400)
    b["comparable_generating_s"] = 1
    assert compare(a, b)["verdict"] == "insufficient-data"
