"""Clock domain, pair identity and guard boundaries in extended recordings."""

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from test_power_shadow import meter, pv, PowerShadow  # noqa: E402
from test_victron_trace import record  # noqa: E402
from replay_victron_shadow import inputs, replay, Strategy  # noqa: E402


@pytest.mark.parametrize(
    "start,stamp,now,reason",
    [
        (110, 96, 110, "meter-expired"),
        (96, 110, 110, "pv-expired"),
        (110, 111, 110, "meter-future"),
        (111, 110, 110, "pv-future"),
        (110, 106.99, 110, "pair-skew"),
        (102, 100, 102, "meter-not-advanced"),
        (110, None, 110, "meter-invalid"),
    ],
)
def test_stale_cause_is_explicit_and_no_estimate_survives(start, stamp, now, reason):
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    r = model.update(pv(), start, meter(stamp), now)
    assert r["State"] == "stale" and r["PairIssue"] == reason
    assert r["Total/Limit"] is None and r["PerPhase/Limit"] is None


def test_no_poll_expiry_and_reset():
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    assert model.update(pv(), 111, None, 111) is None
    assert model.update(pv(), 113, None, 113)["PairIssue"] == "pair-expired"
    row = model.update(pv(), 113.25, meter(116.25), 116.25)
    assert row["PairIssue"] is None
    assert (row["PvStartTimestamp"], row["MeterTimestamp"]) == (113.25, 116.25)


def timed(now, start, meter_ts, gx):
    r = record(now, meter_ts)
    r["shadow"].update(
        {
            "PvStartTimestamp": start,
            "MeterTimestamp": meter_ts,
            "Victron/GxTimestamp": gx,
            "Victron/PairTimestamp": meter_ts,
            "Victron/LastUpdateTimestamp": int(gx),
        }
    )
    return r


def test_replay_uses_start_for_hold_and_precise_gx():
    s = inputs(timed(106, 103.125, 105.875, 104.75))
    assert (s[0], s[3]) == (103.125, 104.75)
    assert inputs(record(106, 105.875))[0] == 105.875


@pytest.mark.parametrize(
    "key,value",
    [
        ("PvStartTimestamp", 101),
        ("PvStartTimestamp", 107),
        ("MeterTimestamp", 105),
        ("Victron/GxTimestamp", None),
        ("Victron/GxTimestamp", 107),
        ("Victron/PairTimestamp", 103),
        ("Victron/LastUpdateTimestamp", 104),
        ("PvStartTimestamp", True),
        ("PvStartTimestamp", float("nan")),
    ],
)
def test_new_format_cannot_fall_back_to_an_untrusted_clock(key, value):
    r = timed(106, 104, 106, 105.1)
    r["shadow"][key] = value
    assert inputs(r) is None


def test_gx_meter_and_pv_must_fit_one_window():
    engine = Strategy(None, 90)
    a = timed(100, 99, 100, 99)
    b = timed(106, 104, 106, 102)
    engine.step(100, inputs(a), 0)
    assert engine.step(106, inputs(b), 0).get("Limit") is None


def test_captured_start_corrects_the_thirty_second_hold():
    rows = []
    for i in range(9):
        t = 100 + 5 * i
        r = timed(t + 1, t, t + (1 if i == 2 else 0.25), t + 0.125)
        if i >= 2:
            r["shadow"].update(GridPower=900, **{"L1/GridPower": -100})
        rows.append(r)

    def last():
        engine = Strategy(None, 90)
        for r in rows:
            row = engine.step(r["timestamp"], inputs(r), 0)
        return row["Limit"]

    assert last() == 12850
    for r in rows:
        for k in (
            "PvStartTimestamp",
            "MeterTimestamp",
            "Victron/GxTimestamp",
            "Victron/PairTimestamp",
        ):
            del r["shadow"][k]
    assert last() == 11950


def test_quality_does_not_invent_causes_for_legacy_logs():
    a, b = record(100), record(101)
    for r in (a, b):
        r["shadow"].update(
            {"Victron/State": "meter-lost", "Victron/Reason": "stale", "State": "stale"}
        )
    b["shadow"]["PairIssue"] = "pair-skew"
    result = replay(map(json.dumps, [a, b]))["quality"]
    assert result["stale_reasons"] == {"unclassified": 1, "pair-skew": 1}


@pytest.mark.parametrize("start,stamp", [(100, 102), (101, 101), (101, 100.5)])
def test_one_clock_cannot_advance_alone(start, stamp):
    engine = Strategy(None, 90)
    engine.step(101, inputs(timed(101, 100, 101, 100.5)), 0)
    assert (
        engine.step(102, inputs(timed(102, start, stamp, 101.5)), 0)["State"]
        == "pair-conflict"
    )


def test_new_meter_cannot_refresh_an_old_inverter_sample():
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    assert model.update(pv(), 100, meter(101), 101)["PairIssue"] == "pv-not-advanced"


def test_age_applies_to_oldest_member_of_a_held_pair():
    model = PowerShadow()
    model.update(pv(), 100, meter(103), 103)
    assert model.update(pv(), 112.01, None, 112.01)["PairIssue"] == "pair-expired"


def test_legacy_mismatch_records_the_two_limiter_reasons_separately():
    a, b = record(100), record(105)
    b["shadow"].update(
        {
            "Victron/Target": 11950,
            "Victron/Reduction": 50,
            "Victron/LimiterReason": "hold",
        }
    )
    q = replay(map(json.dumps, [a, b]))["quality"]
    assert q["mismatches"] == {"Limit": 1}
    assert q["limit_mismatch_reasons"] == {"hold/tighten": 1}


def test_trial_overlap_checks_meter_even_if_other_clocks_have_moved_on():
    from shadow_daily import overlaps_trial

    row = timed(105, 104, 102, 104.5)
    assert overlaps_trial([(101, 102)], 105, inputs(row))
    assert not overlaps_trial([(101, 101.99)], 105, inputs(row))
    row["shadow"]["PairIssue"] = "pair-skew"
    assert inputs(row) is None


def test_capture_replays_full_precision_at_repeated_hold_boundaries():
    from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow
    from simulate_victron_shadow import gx_sample

    site = VictronShadow()
    pairs = PowerShadow()
    lines = []
    for i in range(180):
        tick = 100 + i * 5
        stamp = tick + (1 if i % 9 == 2 else 0.25)
        now = tick + 1
        data = record(now, stamp)
        levels = (1000, 0, -1000) if i % 9 < 2 else (100, 0, -1000)
        pair = pairs.update(pv(), tick, meter(stamp, levels), now)
        site.observe(tick, pv(), None, pair)
        result = site.evaluate(now, (tick + 0.125, gx_sample()), 1)
        result.update(GxTimestamp=tick + 0.125, LastUpdateTimestamp=tick)
        data["shadow"] = dict(pair, **{"Victron/" + k: v for k, v in result.items()})
        lines.append(json.dumps(data))
    q = replay(lines)["quality"]
    assert q["matching_rows"] == q["comparable_rows"] == 179
    assert q["timing"]["pv_start"]["updates"] == 180
    assert q["mismatches"] == {}
