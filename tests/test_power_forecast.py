"""Only already observed AC and register samples may enable faster recovery."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_grid_return import site, supply  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, DIAG  # noqa: E402


def model(enabled=True, rate=5, delay=2, readback=1):
    return PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        forecast=enabled,
        gradient=rate,
        response_delay=delay,
        readback_delay=readback,
        device_ttl=90,
        retained_limit=True,
    )


def tick(m, t, mode=1, request=None, loads=(2000, 3000, 4000), **changes):
    if request is not None:
        assert m.request(request)
    f = site(t, mode, m.inverter.power, loads=loads)
    s = supply(f)
    s = replace(s, evidence=replace(s.evidence, load_cap_w=sum(loads)))
    if t < 10:
        s = replace(s, source=2, active=0)
    m.step(supply=replace(s, **changes))
    return m.paths[DIAG + "CommandWatts"]


def trained(mode=1, **kwargs):
    m = model(**kwargs)
    for t in range(24):
        cmd = tick(m, t, mode, 5400 if t in (11, 12, 13) else None)
        if t == 13:
            assert cmd == 5400
    return m


def test_forecast_requires_checked_grid_model():
    with pytest.raises(ValueError):
        PowerLimitModel(forecast=True)


@pytest.mark.parametrize("delay,readback", [(0, 1), (2, 1), (2, 2), (3, 2)])
def test_fit_is_observed_not_injected_and_acceleration_needs_a_fresh_request(
    delay, readback
):
    m = trained(delay=delay, readback=readback)
    assert m.inverter.limit == 5400
    assert m.forecast.fit["w_per_s"] == 1500
    assert m.forecast.fit["delay_s"] == delay
    assert m.forecast.fit["readback_s"] == readback
    cmd = tick(m, 24, request=8200)
    assert 6000 < cmd <= 8200
    assert m.paths[DIAG + "ForecastStepWatts"] == cmd - 5400
    assert tick(m, 25, request=8900) is None
    assert tick(m, 26, request=3000) == 3000


@pytest.mark.parametrize(
    "issue",
    [
        "lost",
        "refused",
        "gap",
        "cloud",
        "switch",
        "stale",
        "bms",
        "unknown",
        "generator",
        "phase",
    ],
)
def test_failed_evidence_discards_the_fast_step(issue):
    m = model()
    for t in range(24):
        if t in (11, 12, 13):
            assert m.request(5400)
        f = site(t, 1, m.inverter.power)
        s = supply(f)
        if t < 10:
            s = replace(s, source=2, active=0)
        if t == 21:
            if issue == "switch":
                s = supply(site(t, 2, m.inverter.power))
            if issue == "stale":
                s = replace(s, feedback=replace(f, second=t - 1))
            if issue == "cloud":
                s = replace(s, feedback=replace(f, available=5600))
            if issue == "bms":
                s = replace(s, bms=False)
            if issue == "unknown":
                s = replace(s, feedback=None)
            if issue == "generator":
                s = replace(s, source=2, active=0)
            if issue == "phase":
                s = replace(s, evidence=replace(s.evidence, phase_ticks=(t, t - 1, t)))
        m.step(
            supply=s,
            lost_ack=t == 13 and issue == "lost",
            refuse=t == 13 and issue == "refused",
            reboot=t == 21 and issue == "gap",
        )
    assert m.forecast.fit is None
    assert m.paths[DIAG + "ForecastStepWatts"] is None


@pytest.mark.parametrize("mode", [1, 2])
def test_declining_load_blocks_acceleration_even_with_high_request(mode):
    m = trained(mode)
    cmd = tick(m, 24, mode, 8900, loads=(1850, 2850, 3850))
    assert cmd is None or cmd <= 5400
    assert m.paths[DIAG + "ForecastStepWatts"] is None


def test_no_increase_beyond_phase_cap_or_grid_request():
    m = trained(2)
    cmd = tick(m, 24, 2, 9000)
    assert 5400 < cmd <= 5950
    m = trained()
    assert tick(m, 24, request=5631) == 5631


def test_small_step_cannot_invent_a_rate():
    m = model()
    for t in range(25):
        tick(m, t, 1, 600 if t in (11, 12, 13) else None)
    assert m.forecast.fit is None
    assert tick(m, 25, request=8900) is None


def test_expired_fit_is_discarded_without_reusing_old_command():
    m = trained()
    for t in range(24, 81):
        tick(m, t, request=5400 if t % 5 == 4 else None)
    assert m.forecast.fit is None
    assert tick(m, 81, request=8900) is None


def test_reset_after_interrupted_rise_and_requalification():
    m = trained()
    assert tick(m, 24, request=8200) > 6000
    assert tick(m, 25, request=8900, source=2, active=0) == 0
    assert m.forecast.fit is None
    for t in range(26, 29):
        assert tick(m, t, request=8000 if t > 26 else None) in (0, None)
    assert tick(m, 29, request=8100) <= 8000


def test_forecast_preserves_recent_lower_ess_request():
    m = trained()
    assert tick(m, 24, request=5700) == 5700
    assert tick(m, 25, request=8200) is None
    assert tick(m, 26, request=5900) is None
    assert tick(m, 27, request=5900) is None
    assert tick(m, 28, request=5900) is None
    assert tick(m, 29, request=8800) <= 5900


@pytest.mark.parametrize("mode,rate", [(1, 5), (2, 5), (1, 0.5), (2, 0.5)])
def test_clipped_or_slow_response_keeps_baseline_in_mixed_profile(mode, rate):
    from simulate_grid_return import run

    trial = run(mode, rate, "adaptive", forecast=True)
    base = run(mode, rate, "adaptive")
    assert trial["prediction"]["scheduled"] == 0
    assert trial["prediction"]["mae_w"] is None
    assert [r["command"] for r in trial["rows"]] == [r["command"] for r in base["rows"]]
    assert trial["peak_export_w"] == base["peak_export_w"]
    assert trial["export_wh"] == base["export_wh"]


@pytest.mark.parametrize("fault", ["rate", "lag", "readback"])
def test_contradicted_prediction_revokes_fit_before_next_rise(fault):
    m = trained()
    if fault == "rate":
        m.inverter.ramp = 150
    elif fault == "lag":
        m.inverter.response_delay = 4
    else:
        m.inverter.readback_delay = 2
    assert tick(m, 24, request=8200) > 6000
    for t in range(25, 28):
        tick(m, t)
    assert m.forecast.fit is None


@pytest.mark.parametrize("mode", [1, 2])
def test_matched_grid_comparison(mode):
    from compare_power_forecast import trial

    base = trial(mode, 5, 2, False, False)
    fast = trial(mode, 5, 2, False, True)
    assert fast["recovery_s"] is not None
    if mode == 1:
        assert fast["recovery_s"] < base["recovery_s"]
    else:
        # With fixed 225 W phase targets, a small residual draw never
        # clears in the baseline window. Do not report this as 90 seconds.
        assert base["recovery_s"] is None
        assert base["rows"][-1]["battery_w"] < -1
    assert fast["discharge_wh"] < base["discharge_wh"]
    assert fast["export_wh"] == 0
    assert fast["prediction"]["samples"] > 0
    assert fast["prediction"]["mae_w"] == 0
    assert fast["commands"] == sum(r["command"] is not None for r in fast["rows"])


def test_future_measurements_are_scored_only_until_a_superseding_command():
    from ess_forecast import evaluate

    rows = [
        dict(t=0, forecast={"pv_w": [1000, 2000, 3000]}, command=3000, pv_w=0),
        dict(t=1, pv_w=900, command=None),
        dict(t=2, pv_w=2100, command=0),
        dict(t=3, pv_w=0, command=None),
    ]
    assert evaluate(rows) == dict(
        scheduled=1, samples=2, mae_w=100, peak_error_w=100, excluded=1
    )
    rows[1]["t"] = 20
    assert evaluate(rows)["samples"] == 0
    assert evaluate(rows)["mae_w"] is None


def test_recovery_needs_five_final_seconds_and_restarts_on_discharge():
    from ess_forecast import recovery_time

    rows = [{"battery_w": v} for v in [-2000, 0, 0, 0, 0, 0, -100, 0, 0, 0, 0, 0]]
    assert recovery_time(rows) == 7
    assert recovery_time(rows[:-1]) is None


@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("rate", [0.5, 5])
@pytest.mark.parametrize("delay", [1, 2, 4])
def test_shed_issues_immediate_cut_and_bounds_every_predicted_step(mode, rate, delay):
    from compare_power_forecast import trial

    result = trial(mode, rate, delay, True, True)
    assert result["grid_seconds"] == 90
    for r in result["rows"]:
        if r["t"] == 45:
            assert r["request"] is None
            assert r["command"] == (950 if mode == 1 else 850)
        if r["forecast"]:
            assert r["t"] < 45
            assert r["command"] <= min(r["request"], r["cap"])
            assert r["pv_w"] == r["observed"]
            assert 0 < r["command"] - r["observed"] == r["forecast"]["step_w"] <= 3000
            assert r["forecast"]["pv_w"][-1] == r["command"]
    assert result["peak_export_w"] > 0


def test_small_decline_reserves_six_seconds_of_lost_load():
    m = trained()
    cmd = tick(m, 24, request=9000, loads=(1950, 2950, 3950))
    assert m.prediction["load_drop_w_s"] == 150
    assert cmd <= 8850 - 6 * 150 - 50


@pytest.mark.parametrize("change", ["mppt", "charge", "discharge", "targets"])
def test_change_to_dc_or_converter_feedback_cannot_reuse_old_fit(change):
    m = trained()
    f = site(24, 1, m.inverter.power)
    updates = {
        "mppt": dict(mppt=2000),
        "charge": dict(charge_limit=500),
        "discharge": dict(discharge_limit=300),
        "targets": dict(targets=(0, 0, 0)),
    }
    assert m.request(8900)
    m.step(supply=supply(replace(f, ve=replace(f.ve, **updates[change]))))
    assert m.forecast.fit is None
    assert m.prediction is None
