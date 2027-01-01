"""Offline adaptive AC-Out policy, with no network or device access."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from test_power_forecast import tick  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, DIAG  # noqa: E402


def profile():
    from ess_adaptive import ResponseHistory

    return ResponseHistory(30000)


def leg(h, start, end, rate, delay=2, readback=1, result="ack"):
    now = h.last + 1
    h.observe(now, start, 14000, start)
    h.observe(now + 1, start, 14000, start)
    h.sent(end, result)
    for i in range(1, 2 + delay + (abs(end - start) + rate - 1) // rate):
        pv = start + (1 if end > start else -1) * min(
            abs(end - start), max(0, i - delay) * rate
        )
        h.observe(now + 1 + i, pv, 14000, end if i >= readback else start)


def test_history_accumulates_independent_directions_and_worst_lag():
    h = profile()
    for i in range(3):
        leg(h, 0, 6000, 1500, delay=1 + i % 2, readback=1 + i % 2)
        leg(h, 6000, 0, 750, delay=3)
    up, down = h.summary("up"), h.summary("down")
    assert up["confidence"] == "repeated"
    assert up["w_per_s"] == 1500 and up["delay_s"] == 2 and up["readback_s"] == 2
    assert down["w_per_s"] == 750 and down["delay_s"] == 3
    assert down["count"] == up["count"] == 3
    assert h.lag == 3


@pytest.mark.parametrize("rate,delay", [(300, 2), (1500, 5)])
def test_new_behavior_requires_requalification(rate, delay):
    h = profile()
    leg(h, 0, 6000, 1500)
    leg(h, 6000, 12000, rate, delay)
    assert h.summary("up")["confidence"] == "changed"
    assert h.summary("up")["count"] == 1


@pytest.mark.parametrize("result", ["lost-ack", "refused"])
def test_failed_commands_and_gaps_revoke_evidence(result):
    h = profile()
    leg(h, 0, 6000, 1500)
    leg(h, 6000, 0, 1500, result=result)
    assert h.summary("up")["count"] == h.summary("down")["count"] == 0
    leg(h, 0, 6000, 1500)
    h.observe(h.last + 2, 6000, 14000, 6000)
    assert h.summary("up")["count"] == 0


def test_clipped_step_cannot_estimate_slope_but_records_slow_readback():
    h = profile()
    leg(h, 0, 600, 1500, readback=3)
    assert h.summary("up")["confidence"] == "insufficient"
    assert h.lag == 3


def test_history_expires_without_new_commands():
    h = profile()
    leg(h, 0, 6000, 1500)
    for t in range(h.last + 1, h.last + 130):
        h.observe(t, 6000, 14000, 6000)
    assert h.summary("up")["count"] == 0


def test_reserve_scales_with_load_charge_and_measured_latency():
    from ess_adaptive import reserve

    assert reserve(50, 2500, 5000, 0, 0) == 50
    assert 200 <= reserve(50, 2500, 5000, 250, 0) <= 500
    assert 500 <= reserve(50, 9000, 5000, 0, 0) <= 1500
    assert 500 <= reserve(50, 2500, 0, 0, 0) <= 2000
    assert reserve(50, 9000, 0, 250, 4) > reserve(50, 9000, 0, 250, 1)
    assert reserve(50, 14000, 0, 10000, 10) == 2000
    assert reserve(2300, 14000, 0, 10000, 10) >= 2300


def adaptive():
    return PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        forecast=True,
        adaptive=True,
        gradient=5,
        response_delay=2,
        retained_limit=True,
        device_ttl=90,
    )


def test_adaptive_requires_checked_sources():
    with pytest.raises(ValueError):
        PowerLimitModel(adaptive=True)


def test_reserve_controls_handoff_and_is_released_on_grid_loss():
    m = adaptive()
    for t in range(14):
        cmd = tick(m, t, request=9000 if t >= 11 else None)
    reserve = m.paths[DIAG + "ReserveWatts"]
    assert reserve >= 500 and cmd == 9000 - reserve
    assert tick(m, 14, source=2, active=0) == 0
    assert m.paths[DIAG + "ReserveWatts"] is None
    assert m.paths[DIAG + "ForecastReason"] == "not-grid"


def test_adaptive_policy_explains_acceleration_and_cut():
    m = adaptive()
    for t in range(24):
        tick(m, t, request=5400 if t in (11, 12, 13) else None)
    cmd = tick(m, 24, request=9000)
    assert m.paths[DIAG + "ForecastReason"] == "forecast"
    assert m.adaptive.history.summary("up")["w_per_s"] == 1500
    assert 6000 < cmd <= 9000 - m.paths[DIAG + "ReserveWatts"]
    assert tick(m, 25, loads=(300, 300, 400)) <= 950
    assert m.prediction is None


@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("rate", [0.5, 5])
def test_adaptive_mixed_trace_contains_directional_diagnostics(mode, rate):
    from simulate_grid_return import run

    rows = run(mode, rate, "adaptive", forecast=True, adaptive=True)["rows"]
    assert all(r["reason"] for r in rows)
    assert rows[180]["reserve_w"] is None
    assert rows[180]["evidence"] == "invalid-source"
    assert any(r["reserve_w"] >= 500 for r in rows if r["source"] == "grid")
    for r in rows:
        assert set(r["response"]) == {"up", "down"}
        if r["forecast"]:
            assert r["reason"] == "forecast"
            assert r["response"]["up"]["count"] > 0


def test_paired_reserve_experiment_controls_first_cut_and_increase():
    from compare_power_forecast import trial

    result = trial(1, 5, 2, True, True, adaptive=True)
    assert result["peak_export_w"] < 7400
    assert result["rows"][35]["command"] <= 500
    assert result["rows"][35]["response"]["up"]["count"] > 0


def test_solar_change_cancels_pending_response():
    h = profile()
    leg(h, 0, 6000, 1500)
    assert h.summary("up")["count"] == 1
    h.observe(h.last + 1, 1000, 1000, 6000)
    assert h.summary("up")["count"] == 0


def test_downward_rate_changes_reserve():
    from dataclasses import replace
    from ess_adaptive import AdaptiveRecovery
    from test_grid_return import site, supply

    experiment = AdaptiveRecovery(30000)
    f = site(0, 1)
    experiment.observe(0, f, supply(f).evidence, 0)
    base = experiment.watts
    leg(experiment.history, 6000, 0, 150, delay=3)
    f = replace(site(experiment.history.last + 1, 1), available=14000)
    experiment.observe(f.second, f, supply(f).evidence, 0)
    assert experiment.watts > base
