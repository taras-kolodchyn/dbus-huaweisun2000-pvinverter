"""ESS DONGLE RECOVERY simulations."""

import pytest
from driver_lab.dongle import measured_until, staircase, started


def test_adaptive_polling_compares_same_workload_without_changing_confirmations():
    from compare_ess_polling import trial
    from ess_dongle import POLICIES

    rows = {p: trial(p, "fixed", 0, 5) for p in POLICIES}
    for result in rows.values():
        assert [w for t, w in result["commands"]] == [9000, 0, 10500]
        assert result["confirmed"] == 3
        assert result["cut_ms"] is not None
        assert result["reversals"] == 1
    fast, slow = rows["fixed-1s"], rows["fixed-5s"]
    for name in ("adaptive", "adaptive-blocks"):
        row = rows[name]
        assert slow["busy_ms"] < row["busy_ms"] < fast["busy_ms"]
        assert row["night_reads"] < slow["night_reads"]
        assert row["fast_reads"] > fast["fast_reads"]
    assert rows["adaptive-blocks"]["busy_ms"] < rows["adaptive"]["busy_ms"]


def test_paired_sweep_reports_missing_outcomes_instead_of_zero():
    from compare_ess_polling import compare
    from ess_dongle import POLICIES

    report = compare(20, 0.5)
    assert set(report) == set(POLICIES)
    for r in report.values():
        assert sum(r["states"].values()) == 20
        assert r["cut_count"] + r["missed"] == 20
        assert r["missed"] > 0 and r["median_cut_ms"] > 0
    blocks = report["adaptive-blocks"]
    paired = blocks["paired_vs_adaptive"]
    assert paired["less_busy"] + paired["more_busy"] + paired["equal_busy"] == 20
    assert blocks["within_3s"] - report["adaptive"]["within_3s"] == (
        paired["gained_3s"] - paired["lost_3s"]
    )
    assert report == compare(20, 0.5)


def test_adaptive_slows_down_after_a_long_round_trip(session):
    lab = session(case="slow-read")
    lab.advance(1600)
    lab.load_drop()
    # A complete inventory and limit read precede the 4 s PV reply.
    lab.advance(5400)
    assert lab.interval >= 2000
    assert lab.summary()["sent"]["pv"] == 1
    lab.advance(20000)
    lab.load_drop()
    assert lab.interval == 500


def test_urgent_request_precedes_telemetry_due_at_the_same_time(session):
    lab = session(policy="fixed-1s", trace=True)
    lab.advance(2799)
    lab.advance(2800, defer_dispatch=True)
    assert lab.request(0)
    lab.advance(2800)
    assert lab.commands == [(2800, 0)]
    assert lab.active.kind == "urgent"


def test_same_clock_gives_same_outcome_independent_of_tick_size(session):
    a = started(session, case="jitter", seed=11)
    b = started(session, case="jitter", seed=11)
    a.advance(20000)
    for tick in range(2000, 20000, 100):
        b.advance(tick)
    b.advance(20000)
    assert a.summary() == b.summary()
    assert a.physical_w == pytest.approx(b.physical_w)


def test_sudden_cloud_does_not_qualify_a_recovery(session):
    lab = started(session, case="lost-ack")
    lab.advance(2500)
    lab.device.registers.inject("sun", 1000)
    lab.advance(103000)
    assert lab.state == "ac-unverified" and not lab.request(500)


def test_zero_and_repeated_requests_cannot_churn_writes(session):
    lab = session()
    lab.advance(2000)
    for _ in range(30):
        assert lab.request(0)
        lab.advance(lab.now + 1000)
    assert lab.device.writes == [0] and lab.confirmed == 1


@pytest.mark.parametrize("bad", [-1, True, 2.5, "2"])
def test_invalid_clock_does_not_change_control_state(session, bad):
    lab = session()
    with pytest.raises(ValueError):
        lab.advance(bad)
    assert not lab.commands and lab.now == 0


def test_ambiguous_before_trip_is_never_duplicated(session):
    lab = started(session, case="lost-ack")
    lab.advance(2010)
    assert lab.request(0)
    measured_until(lab, 18000)
    assert lab.state == "cuts-only"
    assert lab.device.writes == [9000]


@pytest.mark.parametrize("sun", [8990, 8995, 9000])
def test_cloud_at_target_cannot_unlock_a_stalled_cut(session, sun):
    lab = started(session, case="stalled")
    lab.advance(2500)
    lab.device.registers.inject("sun", sun)
    lab.advance(12000)
    assert lab.recovery is None and lab.observed is None
    assert not lab.request(6000)
    lab.advance(103000)
    assert lab.recovery == "ac-unverified"
    assert lab.device.writes == [9000]


@pytest.mark.parametrize("register,changed", [(30075, 20000), (42017, 500)])
def test_reconnect_checks_model_parameters(session, register, changed):
    lab = started(session, case="lost-ack")
    lab.advance(2500)
    lab.device.registers.values[register] = changed
    lab.advance(10000)
    assert lab.state == "config-changed"
    assert not lab.request(0) and lab.device.writes == [9000]


@pytest.mark.parametrize(
    "register,changed", [(30075, 20000), (42017, 500), (42019, 10)]
)
def test_idle_audit_rejects_configuration_drift(session, register, changed):
    lab = started(session)
    lab.advance(6000)
    lab.device.registers.values[register] = changed
    lab.advance(25000)
    assert lab.state == "config-changed"
    assert lab.observed is None and not lab.request(1000)


def test_unobserved_recovery_is_inconclusive_even_with_good_sun(session):
    lab = started(session, case="lost-ack")
    lab.advance(17000)
    assert lab.state == "ambiguous-response"
    assert lab.observed is None and not lab.request(1000)
    assert lab.summary()["evidence_issue"] == "missing-site"
    lab.advance(103000)
    assert lab.state == "ac-unverified"


def test_small_steps_do_not_starve_ac_response(session):
    lab = staircase(session)
    assert lab.commands == [(2000, 9000), (8000, 8850)]
    assert lab.physical_w == 9000
    assert lab.observed == 8850
    lab.advance(10300)
    assert lab.physical_w == 8850


@pytest.mark.parametrize("mode,expected", [("restart", 12000), ("continue", 8900)])
def test_unfiltered_plant_hypotheses(session, mode, expected):
    lab = staircase(session, ramp_mode=mode, group_ms=0)
    # In continue mode 8900 W already settled before the last 50 W cut.
    assert lab.confirmed == 4 and lab.physical_w == expected


@pytest.mark.parametrize(
    "register,value,field",
    [
        (30075, 20000, "rating"),
        (42017, 500, "gradient"),
        (42014, 0, "scheduling"),
        (42019, 10, "timer"),
    ],
)
def test_drift_after_match_inhibits_next_cut(session, register, value, field):
    lab = started(session, case="lost-ack")
    measured_until(lab, 12000)
    assert lab.state == "cuts-only"
    lab.device.registers.values[register] = value
    assert lab.request(6000)
    lab.advance(17000)
    assert lab.summary()["config_drift"] == field
    assert lab.state == "config-changed" and not lab.request(0)
    assert lab.device.writes == [9000]


@pytest.mark.parametrize(
    "case,gradient,field",
    [
        ("rating-changed", 5, "rating"),
        ("gradient-changed", 5, "gradient"),
        ("gradient-changed", 0.5, "gradient"),
    ],
)
def test_configuration_drift_during_ambiguous_command(session, case, gradient, field):
    lab = started(session, case=case, gradient=gradient)
    measured_until(lab, 14000)
    assert lab.state == "config-changed" and lab.observed is None
    assert lab.device.writes == [9000] and lab.drift == field


def test_invalid_configuration_at_startup_never_permits_a_command(session):
    lab = session(gradient=0.5)
    lab.device.registers.values[42017] = 5000
    lab.advance(5000)
    assert lab.state == "config-changed" and lab.observed is None
    assert not lab.request(0) and not lab.commands


@pytest.mark.parametrize("seed", [1, 11])
def test_delayed_inventory_is_tick_independent(session, seed):
    a, b = (session(case="jitter", seed=seed, trace=True) for _ in range(2))
    for lab in (a, b):
        lab.advance(2000)
        assert lab.request(9000) == (seed == 11)
    a.advance(45000)
    for t in range(2010, 45001, 10):
        b.advance(t)
    assert a.summary() == b.summary() and a.trace == b.trace


@pytest.mark.parametrize("sun", [8990, 8995, 9000])
def test_matching_cloud_with_gradual_descent_requires_independent_sun(session, sun):
    lab = started(session, case="stalled")
    # Cloud motion alone follows the same 1500 W/s trajectory as a working cut.
    for t, available in enumerate([12000, 12000, 10650, 9150, sun], start=3):
        lab.advance(t * 1000)
        lab.device.registers.inject("sun", available)
        lab.site_sample(lab.now, available, available)
    measured_until(lab, 15000, solar_floor=sun)
    assert lab.state == "ambiguous-response"
    assert lab.summary()["evidence_issue"] == "insufficient-sun"
    assert lab.observed is None and not lab.request(1000)
    assert lab.device.writes == [9000]
