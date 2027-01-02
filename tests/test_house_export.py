"""Prior-poll replay must not read the answer from the current meter epoch."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from calibrate_house import evaluate  # noqa: E402
from house_profile import Capture  # noqa: E402
from test_victron_trace import record  # noqa: E402


def sample(t, meter, pv, grid, *, incoming=60, load=1500, position=2, state=3, soc=88):
    r = record(t, meter, BatteryLifeState=state, Soc=soc)
    s = r["shadow"]
    s.update(
        {
            "Victron/Position": position,
            "Generation": pv,
            "GridPower": grid,
            "Victron/Mppt1/Current": 0,
            "Victron/Mppt2/Current": 0,
        }
    )
    r["pv"]["Ac/Power"] = pv
    for phase in (1, 2, 3):
        s[f"L{phase}/GridPower"] = grid / 3
        s[f"Victron/L{phase}/InputPower"] = incoming / 3
        s[f"Victron/L{phase}/OutputPower"] = (load - (pv if position == 1 else 0)) / 3
    return r


def capture(rows, windows=()):
    return list(Capture(map(json.dumps, rows), windows))


def training(position=2):
    # Charge-maintenance history never saw the later discharging condition.
    return capture(
        sample(t, t, 120, 1200, incoming=1260, position=position, state=5, soc=81)
        for t in range(10, 40)
    )


def validation(rows, position=2, **kwargs):
    data = evaluate(training(position), capture(rows), **kwargs)
    (group,) = data["groups"]
    return group["validation"]


def scene(*, position=2, grid=-240, incoming=60, soc=88):
    # The previous poll saw 60 W VE.Bus input and 30 W upstream
    # consumption with PV at 60 W. Only the current PV has changed.
    for t in (100, 101):
        yield sample(
            t, 100, 60, 30 if position == 2 else 90, position=position, soc=soc
        )
    for t in range(102, 106):
        yield sample(t, 102, 330, grid, incoming=incoming, position=position, soc=soc)


def test_upstream_generation_can_export_despite_a_positive_import_target():
    v = validation(scene())
    assert v["guarded"]["missed_export_s"] == 3
    r = v["rolling"]
    assert r["reference_s"] == 3 and r["reference_pairs"] == 1
    assert r["missed_export_s"] == 0 and r["false_export_s"] == 0
    assert r["energy_wh"]["export"] == 0.2
    assert r["matched_export_wh"] == 0.2
    assert r["persistence"]["missed_export_s"] == 3
    assert r["max_balance_error_w"] < 1e-6


def test_current_grid_and_converter_readings_are_scored_but_never_predict_themselves():
    before = validation(scene())["rolling"]
    rows = list(scene(grid=600, incoming=510))
    for r in rows[2:]:
        r["shadow"]["Victron/BatteryPower"] = 720
    after = validation(rows)["rolling"]
    assert after["energy_wh"] == before["energy_wh"]
    assert after["grid_mae_w"] == 840
    assert after["false_export_s"] == 3 and after["false_export_wh"] == 0.2
    assert after["matched_export_wh"] == 0


def test_previous_target_cannot_override_immediate_battery_limits():
    r = validation(scene(soc=80), floor=80)["rolling"]
    assert r["reference_s"] == 3
    assert r["energy_wh"]["discharge"] == r["energy_wh"]["export"] == 0
    assert r["energy_wh"]["grid_import"] == 1
    assert r["missed_export_s"] == 3


def test_ac_out_pv_is_already_in_the_output_load_balance():
    r = validation(scene(position=1, grid=90), position=1)["rolling"]
    assert r["reference_s"] == 3
    assert r["energy_wh"]["grid_import"] == 0.075
    assert r["energy_wh"]["export"] == 0


def test_same_pv_and_meter_pair_keeps_the_previous_reference_until_both_advance():
    rows = list(scene())
    rows.extend(sample(t, 106, 360, -270) for t in range(106, 109))
    ticks = capture(rows)
    assert [x.reference.meter_time for x in ticks] == [100, 100, 100, 100, 102, 102]
    assert ticks[-1].reference.active_in == (20, 20, 20)
    assert ticks[-1].reference.upstream_w == 30


@pytest.mark.parametrize(
    "kind", ["trial", "gap", "bus", "stale", "conflict", "mode", "target", "state"]
)
def test_prior_observations_do_not_cross_discontinuities(kind):
    rows = list(scene())
    windows = []
    if kind == "trial":
        windows = [(101.1, 101.8)]
    elif kind == "gap":
        rows = rows[:2] + [sample(t, 110, 330, -240) for t in range(110, 114)]
    elif kind == "bus":
        rows[1] = dict(version=1, timestamp=101, error="bus-unavailable")
    elif kind == "stale":
        rows[1]["shadow"]["State"] = "stale"
    elif kind == "conflict":
        rows[1] = sample(101, 100, 60, 450)
    else:
        key = {
            "mode": "Hub4Mode",
            "target": "GridSetpoint",
            "state": "BatteryLifeState",
        }[kind]
        for r in rows[2:]:
            r["shadow"]["Victron/" + key] = dict(mode=2, target=100, state=4)[kind]
    rows.extend(sample(t, t, 330, -240) for t in range(115, 120))
    ticks = capture(rows, windows)
    assert ticks
    assert ticks[-1].reference.meter_time == 117
    assert not any(x.reference and x.reference.meter_time == 100 for x in ticks)
    if kind in ("trial", "target", "state"):
        assert ticks[0].time == 102 and ticks[0].reference is None
    else:
        assert ticks[0].time >= 115


def test_an_unobserved_step_cannot_be_detected_by_copying_the_present_residual():
    rows = [sample(t, 100, 60, 450, incoming=60) for t in (100, 101)]
    rows.extend(sample(t, 102, 330, -240) for t in range(102, 106))
    r = validation(rows)["rolling"]
    assert r["missed_export_wh"] == 0.2
    assert r["energy_wh"]["export"] == 0
    assert r["energy_wh"]["grid_import"] == 0.15


def test_warmup_can_supply_input_history_without_inventing_negative_load_ticks():
    rows = list(scene())
    for r in rows[:2]:
        r["shadow"]["Victron/L2/OutputPower"] = -15
    ticks = capture(rows)
    assert [x.time for x in ticks] == [102, 103, 104]
    assert all(min(x.loads) >= 0 for x in ticks)
    r = validation(rows)["rolling"]
    assert r["reference_s"] == 3
    assert r["missed_export_s"] == 0


@pytest.mark.parametrize(
    "key,value",
    [
        ("Victron/L2/InputPower", 40000),
        ("Victron/L1/InputPower", None),
        ("Victron/ActiveInput", 0),
        ("Victron/BatteryConnected", 0),
        ("Victron/L1/OutputPower", 45000),
    ],
)
def test_bad_reference_cannot_enable_rolling_estimate(key, value):
    rows = list(scene())
    for r in rows[:2]:
        r["shadow"][key] = value
    rows.extend(sample(t, t, 330, -240) for t in range(106, 109))
    ticks = capture(rows)
    assert ticks and ticks[-1].reference.meter_time == 106
    assert not any(x.reference and x.reference.meter_time == 100 for x in ticks)


def test_previous_paired_meter_time_must_precede_new_pv_start():
    rows = list(scene())
    for r in rows:
        s = r["shadow"]
        m = s["LastUpdateTimestamp"]
        s.update(
            {
                "MeterTimestamp": m,
                "PvStartTimestamp": 99 if m == 100 else 101,
                "Victron/PairTimestamp": m,
                "Victron/GxTimestamp": r["timestamp"],
            }
        )
    # Move the earlier poll to t=101. It was first observed only when the
    # next PV read had begun, so it cannot be used to score that read.
    ticks = capture(rows[1:])
    assert ticks and all(x.reference is None for x in ticks)


def test_repeated_seconds_do_not_count_as_independent_export_polls():
    v = validation(scene())
    assert v["export_pairs"] == 1
    assert v["export_s"] == 3
    assert v["rolling"]["reference_pairs"] == 1
    assert v["rolling"]["reference_s"] == 3
    assert v["rolling"]["false_export_pairs"] == 0
    assert v["rolling"]["missed_export_pairs"] == 0
    assert v["rolling"]["absolute_export_error_wh"] == 0
    assert v["rolling"]["persistence"]["absolute_export_error_wh"] == 0.2
    assert v["export_by_battery_life"] == {"3": 0.2}


def test_no_reference_has_explicit_fallback_and_no_claim_of_extra_coverage():
    rows = list(scene())
    for r in rows[2:]:
        r["shadow"]["Victron/BatteryLifeState"] = 4
    v = validation(rows)
    assert v["rolling"]["reference_s"] == 0
    assert v["rolling"]["fallback_s"] == 3
    assert v["rolling"]["energy_wh"] == v["guarded"]["energy_wh"]
    assert v["rolling"]["missed_export_pairs"] == 1


def test_aggregate_cancellation_cannot_hide_wrong_direction_or_magnitude():
    rows = list(scene(grid=-120))
    rows.extend(sample(t, 106, 330, 180) for t in range(106, 110))
    r = validation(rows)["rolling"]
    assert r["reference_pairs"] == 2
    assert r["false_export_pairs"] == 1
    assert r["false_export_s"] == 3
    assert r["false_export_wh"] == 0.1
    assert r["matched_export_wh"] == pytest.approx(480 / 3600, abs=0.00001)
    assert r["absolute_export_error_wh"] == pytest.approx(840 / 3600, abs=0.00001)


def test_precise_pv_start_and_meter_timestamps_support_disjoint_polls():
    rows = list(scene())
    for r in rows:
        s = r["shadow"]
        m = s["LastUpdateTimestamp"]
        s.update(
            {
                "MeterTimestamp": m,
                "PvStartTimestamp": m - 0.25,
                "Victron/PairTimestamp": m,
                "Victron/GxTimestamp": r["timestamp"],
            }
        )
    v = validation(rows)
    assert v["rolling"]["reference_s"] == 3
    assert v["rolling"]["energy_wh"]["export"] == 0.2


def placement(tmp_path, rows):
    capture = tmp_path / "saved.jsonl"
    capture.write_text("\n".join(map(json.dumps, rows)))
    command = Path(__file__).resolve().parents[1] / "tools/house_comparison.py"
    return json.loads(
        subprocess.check_output([sys.executable, "-IS", str(command), str(capture)])
    )


def test_placement_report_separates_observed_replay_from_synthetic_policies(tmp_path):
    report = placement(tmp_path, scene())
    assert len(report["cases"]) == 16
    assert all(c["seconds"] == 3 and c["export_wh"] == 0 for c in report["cases"])
    assert report["rolling"]["energy_wh"]["export"] == 0.2
    assert report["rolling"]["reference_s"] == 3
    assert report["rolling"]["missed_export_pairs"] == 0


def test_no_rolling_result_without_eligible_intervals(tmp_path):
    report = placement(tmp_path, [sample(100, 100, 330, -240)])
    assert report["rolling"] is None and report["cases"] == []


def test_live_recovery_breaks_history_even_if_cached_pv_looks_valid():
    rows = list(scene())
    rows[1]["shadow"]["Victron/State"] = "recovering"
    ticks = capture(rows)
    assert ticks and all(t.reference is None for t in ticks)


def test_previous_grid_read_alone_is_not_a_setpoint_when_pv_is_clipped_by_bms():
    # With a full battery and 3 kW PV on AC-In, the old input request
    # cannot charge. Only the 1.5 kW load and 30 W upstream absorb PV.
    rows = list(scene(soc=100))
    rows[2:] = [
        sample(t, 102, 3000, -1470, load=1500, soc=100) for t in range(102, 106)
    ]
    rows[:2] = [sample(t, 100, 60, 1770, incoming=1800, soc=100) for t in (100, 101)]
    r = validation(rows)["rolling"]
    assert r["energy_wh"]["charge"] == 0
    assert r["energy_wh"]["export"] == 1.225
    assert r["grid_mae_w"] == 0


def test_per_phase_uses_all_three_inputs_even_if_one_phase_hits_its_limit():
    rows = list(scene())
    for r in rows:
        r["shadow"]["Victron/Hub4Mode"] = 2
    for r in rows[:2]:
        s = r["shadow"]
        s["Victron/L1/InputPower"] = -9000
        s["Victron/L2/InputPower"] = 4530
        s["Victron/L3/InputPower"] = 4530
    from house_comparison import GridReplay

    replay = GridReplay(20, rolling=True)
    tick = capture(rows)[0]
    net = replay.step(tick)
    assert replay.case.flow.converter[0] == pytest.approx(8000)
    assert net == pytest.approx(1260)
