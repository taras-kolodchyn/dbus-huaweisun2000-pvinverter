"""The timed controller lab uses one simulated wire and a monotonic clock."""

from pathlib import Path
import socket
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


@pytest.fixture
def session(monkeypatch):
    from ess_dongle import TimedDongle

    def forbid(*args, **kwargs):
        pytest.fail("in-memory tests cannot open sockets")

    monkeypatch.setattr(socket, "socket", forbid)
    return TimedDongle


def started(session, **options):
    lab = session(**options)
    assert not lab.request(9000)
    lab.advance(2000)
    assert lab.observed == 30000 and lab.power == 12000
    assert lab.request(9000)
    return lab


def measured_until(lab, end, *, solar_floor=11500):
    """Separate synthetic site meter and irradiance channel at one hertz."""
    for stamp in range((lab.now // 1000 + 1) * 1000, end + 1, 1000):
        lab.advance(stamp)
        lab.site_sample(stamp, lab.physical_w, solar_floor)
    lab.advance(end)


def test_register_confirmation_and_ac_settling_are_separate(session):
    lab = started(session)
    lab.advance(2400)
    assert lab.observed == 30000 and lab.device.writes == [9000]
    lab.advance(4000)
    assert lab.observed == 9000 and lab.physical_w == 12000
    lab.advance(6500)
    assert lab.physical_w == 9000
    assert lab.summary()["confirmed"] == 1


@pytest.mark.parametrize("policy", ["adaptive", "adaptive-blocks"])
def test_foreign_limit_between_ack_and_verify_blocks_further_commands(session, policy):
    lab = started(session, policy=policy)
    lab.advance(2400)
    assert lab.device.writes == [9000] and lab.verify_at is not None
    lab.device.registers.inject("external-limit", 7500)
    lab.advance(5000)
    assert lab.state == "foreign-limit"
    assert lab.confirmed == 0 and lab.observed is None
    assert not lab.request(0) and not lab.request(30000)
    lab.advance(12000)
    assert lab.device.writes == [9000]


@pytest.mark.parametrize("fault", ["lost-ack", "slow-confirm", "late-write"])
def test_reconnect_requires_independent_evidence_and_a_fresh_tighter_cut(
    session, fault
):
    lab = started(session, case=fault)
    measured_until(lab, 5400)
    assert not lab.request(6000)
    assert lab.observed is None
    measured_until(lab, 17000)
    assert lab.recovery == "matched"
    assert lab.device.writes == [9000]
    assert lab.summary()["confirmed"] == 0
    assert not lab.request(10000) and not lab.request(9000)
    assert lab.request(6000)
    lab.advance(22000)
    assert lab.device.writes == [9000, 6000]
    if fault == "late-write":
        assert lab.summary()["late_replies"] == 1


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("foreign", "foreign-limit"),
        ("replacement", "identity-mismatch"),
        ("old-limit", "previous-limit"),
        ("percent", "config-changed"),
        ("stalled", "ac-unverified"),
        ("changed", "inconsistent-limit"),
    ],
)
def test_ambiguous_command_never_retried_or_released(session, fault, reason):
    lab = started(session, case=fault)
    lab.advance(115000)
    assert lab.recovery == reason
    assert lab.observed is None
    assert not lab.request(0) and not lab.request(30000)
    assert lab.device.writes == ([] if fault == "old-limit" else [9000])


def test_weak_sun_does_not_validate_a_lost_command(session):
    lab = session(case="lost-ack")
    lab.advance(2000)
    assert lab.request(14000)
    lab.advance(120000)
    assert lab.recovery == "ac-unverified" and lab.observed is None


def test_slow_ramp_does_not_unlock_from_register_alone(session):
    lab = started(session, case="lost-ack", gradient=0.5)
    measured_until(lab, 18000)
    assert lab.observed is None and not lab.request(0)
    measured_until(lab, 30000)
    assert lab.recovery == "matched"


@pytest.mark.parametrize(
    "value", [True, -1, 30001, float("inf"), float("nan"), None, []]
)
def test_invalid_requests_never_send(session, value):
    lab = session()
    lab.advance(3000)
    assert not lab.request(value)
    lab.advance(6000)
    assert not lab.device.writes


def test_load_drop_expedites_telemetry_without_interrupting_active_read(session):
    lab = session(case="slow-read")
    lab.advance(1700)
    lab.load_drop()
    lab.advance(4500)
    assert lab.summary()["sent"]["pv"] == 1
    assert lab.summary()["writes"] == 0
    lab.advance(9000)
    assert lab.summary()["sent"]["pv"] >= 2


@pytest.mark.parametrize(
    "policy,expected",
    [
        ("fixed-1s", 60),
        ("fixed-5s", 12),
        ("adaptive", 12),
    ],
)
def test_poll_rate_without_control(session, policy, expected):
    lab = session(policy=policy)
    lab.advance(61000)
    assert abs(lab.summary()["sent"]["pv"] - expected) <= 1
    assert not lab.device.writes


def test_night_needs_explicit_signal_and_day_wakes_immediately(session):
    lab = session()
    lab.advance(2000)
    lab.night(True)
    lab.advance(63000)
    count = lab.summary()["sent"]["pv"]
    assert count <= 4
    assert not lab.request(9000)
    lab.night(False)
    lab.advance(63500)
    assert lab.summary()["sent"]["pv"] > count


def test_tighter_request_supersedes_queued_raise_and_silence_latches(session):
    lab = started(session)
    lab.advance(2150)
    assert lab.request(7000)
    assert lab.request(0)
    assert lab.request(8000)
    lab.advance(12000)
    assert lab.device.writes == [9000, 0]
    lab.advance(65000)
    assert not lab.request(30000)
    assert lab.state == "ess-timeout"
    assert lab.device.writes == [9000, 0]


def test_monotonic_clock_and_bounded_polling(session):
    lab = session(case="jitter", seed=13)
    lab.advance(120000)
    with pytest.raises(ValueError):
        lab.advance(1)
    assert 0 < lab.summary()["busy_ms"] <= 120000
    assert not lab.device.writes


def test_owner_loss_cancels_queued_request(session):
    from ess_timed_site import TimedModel

    lab = session()
    model = TimedModel(lab)
    model.ownership.update(":1.1")
    model.step(sample_site=lambda *a: None)
    assert model.request(9000, sender=":1.1")
    assert not model.request(1000, sender=":1.2")
    for _ in range(5):
        model.step(sample_site=lambda *a: None)
    assert not lab.device.writes
    assert lab.state == "foreign-sender"


def test_no_fresh_pv_timestamp_for_cached_reads(session):
    from ess_timed_site import TimedModel
    from simulate_dbus_power_limit import LIMIT

    model = TimedModel(session(policy="fixed-5s"))
    model.ownership.update(":1.1")

    def sample(*args):
        return None

    model.step(sample_site=sample)
    assert model.new_sample and model.paths[LIMIT] == 30000
    assert model.request(9000, sender=":1.1")
    model.step(sample_site=sample)
    assert not model.new_sample and model.paths[LIMIT] == 30000
    model.step(sample_site=sample)
    assert model.paths[LIMIT] == 30000
    model.step(sample_site=sample)
    assert model.paths[LIMIT] == 9000


def test_lost_raise_cannot_become_a_confirmed_cut():
    from ess_dongle import Intent, Reconciliation

    check = Reconciliation(Intent(100, 3000, 4000, 7000), 30000, 1500)
    assert check.observe(5000, 4000, 3999) is None
    assert check.observe(6000, 4000, 3998) is None


def test_two_recovery_samples_cannot_span_an_outage():
    from ess_dongle import Intent, Reconciliation

    check = Reconciliation(Intent(100, 30000, 4000, 7000), 30000, 1500)
    for t in range(1000, 5001, 1000):
        check.site(t, max(4000, 7000 - t), 6900)
    assert check.observe(5000, 4000, 3999) is None
    for t in range(6000, 25001, 1000):
        check.site(t, 4000, 6900)
    assert check.observe(25000, 4000, 3998) is None
    check.site(26000, 4000, 6900)
    assert check.observe(26000, 4000, 3998) == "matched"


def test_inflight_command_can_land_after_owner_loss_but_never_confirms(session):
    lab = started(session)
    lab.advance(2010)
    lab.stop("owner-lost")
    lab.advance(12000)
    assert lab.state == "owner-lost" and lab.device.writes == [9000]
    assert lab.confirmed == 0 and lab.observed is None and not lab.request(0)


def test_after_recovery_foreign_writer_blocks_even_a_tighter_cut(session):
    lab = started(session, case="lost-ack")
    measured_until(lab, 12000)
    assert lab.state == "cuts-only"
    lab.device.registers.inject("external-limit", 500)
    assert lab.request(3000)
    lab.advance(15000)
    assert lab.device.writes == [9000] and lab.state == "foreign-limit"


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


def staircase(session, **options):
    lab = session(**options)
    for i, w in enumerate((9000, 8950, 8900, 8850)):
        lab.advance(2000 + i * 2000, defer_dispatch=True)
        assert lab.request(w)
    lab.advance(10000)
    return lab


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


@pytest.mark.parametrize(
    "error,reason",
    [
        ("stale", "stale-site"),
        ("duplicate", "site-gap"),
        ("invalid", "invalid-site"),
        ("future", "stale-site"),
        ("jump", "implausible-drop"),
        ("gap", "site-gap"),
        ("reverse", "unexpected-motion"),
        ("disagree", "ac-disagreement"),
        ("cloud", "insufficient-sun"),
    ],
)
def test_bad_ac_or_reference_cannot_be_repaired_by_matching_endpoint(
    session, error, reason
):
    lab = started(session, case="lost-ack")
    for t in range(3000, 18000, 1000):
        lab.advance(t)
        ac, solar, stamp = lab.physical_w, 11500, t
        if t == 4000:
            if error == "stale":
                stamp -= 1
            if error == "future":
                stamp += 1
            if error == "duplicate":
                lab.site_sample(stamp, ac, solar)
            if error == "invalid":
                solar = float("nan")
            if error == "jump":
                ac = 9000
            if error == "gap":
                continue
            if error == "cloud":
                solar = 9010
        if t == 6000 and error == "reverse":
            ac = 11500
        if error == "disagree":
            ac = max(ac, 9200)
        lab.site_sample(stamp, ac, solar)
    assert lab.state == "ambiguous-response" and not lab.request(0)
    assert lab.summary()["evidence_issue"] == reason
    assert lab.device.writes == [9000]


def test_short_step_without_intermediate_meter_sample_stays_unverified(session):
    lab = session(case="lost-ack")
    lab.advance(2000)
    assert lab.request(11500)
    measured_until(lab, 15000, solar_floor=12000)
    assert lab.state == "ambiguous-response"
    assert lab.summary()["evidence_issue"] == "unobserved-descent"


@pytest.mark.parametrize("target", [0, 3000, 8849])
def test_large_or_zero_cut_overtakes_group_without_wait(session, target):
    lab = started(session)
    lab.advance(4000)
    assert lab.request(8950)
    lab.advance(4100)
    assert lab.request(target)
    lab.advance(12000)
    assert lab.commands == [(2000, 9000), (4100, target)]


def test_grid_drop_flushes_small_cut_and_heartbeat_does_not_extend_it(session):
    for drop, expected in [(True, 4100), (False, 8000)]:
        lab = started(session)
        lab.advance(4000)
        assert lab.request(8950)
        lab.advance(4100)
        if drop:
            lab.load_drop()
        assert lab.request(8950)
        assert lab.request(9500)
        lab.advance(12000)
        assert lab.commands == [(2000, 9000), (expected, 8950)]


def test_grouping_preserves_the_lowest_pending_request_and_verification(session):
    lab = started(session)
    lab.advance(2200)
    assert lab.request(8950)
    lab.advance(2300)
    assert lab.request(0)
    lab.advance(3300)
    assert lab.device.writes == [9000] and not lab.confirmed
    lab.advance(9000)
    assert lab.commands == [(2000, 9000), (3400, 0)]
    assert lab.confirmed == 2


def test_queued_burst_is_cancelled_on_owner_loss(session):
    lab = started(session)
    lab.advance(4000)
    assert lab.request(8950)
    lab.stop("owner-lost")
    lab.advance(12000)
    assert lab.device.writes == [9000]


@pytest.mark.parametrize(
    "bad",
    [
        dict(group_ms=-1),
        dict(group_ms=True),
        dict(group_ms=6001),
        dict(ramp_mode="guess"),
    ],
)
def test_invalid_lab_policy_is_rejected(session, bad):
    with pytest.raises(ValueError):
        session(**bad)


@pytest.mark.parametrize("reg,value", [(30075, 12000), (42017, 500)])
def test_drift_while_observing_ramp_cannot_briefly_unlock(session, reg, value):
    lab = started(session, case="lost-ack", trace=True)
    measured_until(lab, 6000)
    # The reconnect inventory is complete. The periodic audit isn't due yet.
    assert lab.state == "reconciling"
    lab.device.registers.values[reg] = value
    measured_until(lab, 14000)
    assert lab.state == "config-changed"
    assert not any(e["event"] == "reconciled" for e in lab.trace)
    assert lab.device.writes == [9000]


@pytest.mark.parametrize(
    "rate,mode,ungrouped,grouped",
    [
        (5, "restart", 10200, 8200),
        (5, "continue", 8200, 8200),
        (0.5, "restart", 29100, 25100),
        (0.5, "continue", 23100, 23100),
    ],
)
def test_response_comparison_scores_ac_and_register_separately(
    session, rate, mode, ungrouped, grouped
):
    from compare_ess_polling import staircase

    for window, expected, count in [(0, ungrouped, 4), (6000, grouped, 2)]:
        row = staircase(rate, mode, window)
        assert row["ac_target_ms"] == expected
        assert row["readback_8s_w"] == 8850 < row["ac_8s_w"]
        assert row["confirmed"] == len(row["commands"]) == count


@pytest.mark.parametrize(
    "kind,address,count,expected",
    [
        ("limits", 40125, 3, (1000, 30000)),
        ("recheck-limits", 40125, 3, (1000, 30000)),
        ("control", 42014, 7, (1, 0, 5000, 90)),
    ],
)
def test_only_complete_adjacent_values_share_a_read(
    session, kind, address, count, expected
):
    import struct
    from simulate_dongle_latency import Exchange

    registers = session().device.registers
    op = Exchange(kind, 0, 1, 0, 200)
    assert op.request() == struct.pack(">BHH", 3, address, count)
    response = registers.respond(op.request())
    assert op.decode(response) == expected
    for bad in (
        response[:-1],
        response + b"x",
        b"\x83\x02",
        b"\x03\x04" + response[2:],
    ):
        with pytest.raises(ValueError):
            op.decode(bad)
    for fn, start, length in [
        (16, address, count),
        (3, address, count + 1),
        (3, address + 1, count),
        (3, 42014, 5),
    ]:
        assert registers.respond(struct.pack(">BHH", fn, start, length)) == bytes(
            [fn | 128, 2]
        )


def test_block_inventory_never_publishes_incomplete_snapshot(session):
    lab = session(policy="adaptive-blocks", trace=True)
    lab.advance(999)
    assert lab.observed is None and not lab.request(0)
    lab.advance(1000)
    assert lab.observed == 30000
    assert [e["kind"] for e in lab.trace if e["event"] == "send"] == [
        "identity",
        "rating",
        "control",
        "limits",
        "pv",
    ]


def test_block_ignores_reactive_gradient_without_shifting_active_fields(session):
    lab = session(policy="adaptive-blocks")
    lab.device.registers.values[42015] = 0x12345678
    lab.advance(2000)
    assert lab.observed == 30000
    lab.device.registers.values[42017] = 500
    lab.advance(14000)
    assert lab.drift == "gradient" and lab.observed is None


def test_blocks_renew_config_before_it_expires_on_a_healthy_link(session):
    lab = session(policy="adaptive-blocks")
    for t in range(2000, 122000, 100):
        lab.advance(t)
        assert lab.observed == 30000, t


@pytest.mark.parametrize(
    "address,bad,field",
    [
        (30075, 20000, "rating"),
        (42017, 500, "gradient"),
        (42019, 10, "timer"),
        (40125, 800, "percent"),
        (42014, 0, "scheduling"),
    ],
)
@pytest.mark.parametrize("night", [True, False])
def test_block_audit_still_checks_every_field_while_idle(
    session, address, bad, field, night
):
    lab = session(policy="adaptive-blocks")
    lab.night(night)
    lab.advance(16300)
    lab.device.registers.values[address] = bad
    lab.advance(31800)
    assert lab.state == "config-changed" and lab.drift == field
    assert lab.observed is None and not lab.commands


@pytest.mark.parametrize("failure", ["exception", "short", "missing-limit"])
def test_block_failure_never_reuses_the_previous_limit(session, monkeypatch, failure):
    lab = session(policy="adaptive-blocks")
    lab.advance(2000)
    assert lab.observed == 30000
    registers = lab.device.registers
    respond = registers.respond

    def damaged(pdu):
        if pdu[1:3] == (40125).to_bytes(2, "big"):
            if failure == "exception":
                return b"\x83\x02"
            if failure == "short":
                return respond(pdu)[:-1]
        return respond(pdu)

    monkeypatch.setattr(registers, "respond", damaged)
    if failure == "missing-limit":
        registers.inject("missing-limit", 20)
    lab.advance(10000)
    assert lab.state == "invalid-reply" and lab.observed is None
    assert not lab.request(0) and not lab.device.writes


def test_rejected_block_does_not_keep_counting_busy_time(session, monkeypatch):
    lab = session()
    exchange = lab.device.exchange

    def reject(op):
        if op.kind == "control":
            raise OSError("FC03 rejected")
        return exchange(op)

    monkeypatch.setattr(lab.device, "exchange", reject)
    lab.advance(20000)
    assert lab.state == "invalid-reply" and lab.active is None
    assert lab.summary()["busy_ms"] == 600
    assert lab.observed is None and not lab.request(0)


def test_blocks_do_not_replace_dedicated_post_write_verification(session):
    lab = started(session, policy="adaptive-blocks", trace=True)
    lab.advance(2200)
    lab.load_drop()
    assert lab.request(0)
    lab.advance(4800)
    assert lab.confirmed == 2 and lab.device.writes == [9000, 0]
    assert [
        (e["ms"], e["kind"])
        for e in lab.trace
        if e["event"] == "send" and 2000 <= e["ms"] < 4800
    ] == [(2000, "urgent"), (3200, "verify"), (3400, "urgent"), (4600, "verify")]


@pytest.mark.parametrize(
    "fault,expected",
    [
        ("lost-ack", "matched"),
        ("old-limit", "previous-limit"),
        ("late-write", "matched"),
        ("slow-confirm", "matched"),
        ("replacement", "identity-mismatch"),
        ("foreign", "foreign-limit"),
        ("cloud-at-limit", "ac-unverified"),
        ("percent", "config-changed"),
        ("gradient-changed", "config-changed"),
        ("rating-changed", "config-changed"),
    ],
)
def test_blocks_preserve_recovery_gates(session, fault, expected):
    lab = started(session, policy="adaptive-blocks", case=fault)
    measured_until(lab, 104000)
    assert lab.recovery == expected and not lab.confirmed
    assert lab.device.writes == ([] if fault == "old-limit" else [9000])
    assert not lab.request(11000)
    if expected != "matched":
        assert lab.observed is None and not lab.request(0)


@pytest.mark.parametrize("addr,bad", [(42019, 10), (42017, 500), (40125, 900)])
def test_blocks_recheck_all_fields_before_a_new_recovered_cut(session, addr, bad):
    lab = started(session, policy="adaptive-blocks", case="lost-ack")
    measured_until(lab, 15000)
    assert lab.recovery == "matched"
    lab.device.registers.values[addr] = bad
    assert lab.request(6000)
    lab.advance(19000)
    assert lab.state == "config-changed" and lab.device.writes == [9000]


@pytest.mark.parametrize("bad", [True, -1, 0.1, 5001])
def test_invalid_simulated_block_cost_is_rejected(session, bad):
    with pytest.raises(ValueError):
        session(block_overhead_ms=bad)


def test_extra_block_latency_is_charged_only_to_combined_reads(session):
    from compare_ess_polling import trial

    before = trial("adaptive", "fixed", 0, 5)
    assert before == trial("adaptive", "fixed", 0, 5, block_overhead_ms=40)
    lab = session(policy="adaptive-blocks", block_overhead_ms=40)
    lab.advance(1079)
    assert lab.observed is None
    lab.advance(1080)
    assert lab.observed == 30000
    assert lab.summary()["requests"] == 5
    assert lab.summary()["busy_ms"] == 1080


def test_fixed_workload_needs_fewer_reads_without_losing_pv_samples(session):
    from compare_ess_polling import trial

    reference = trial("adaptive", "fixed", 0, 5)
    blocks = trial("adaptive-blocks", "fixed", 0, 5)
    assert blocks["requests"] < reference["requests"]
    assert blocks["sent"]["pv"] == reference["sent"]["pv"]
    assert blocks["sent"]["verify"] == reference["sent"]["verify"] == 3
    assert blocks["commands"][:2] == reference["commands"][:2]
    assert [w for _, w in blocks["commands"]] == [9000, 0, 10500]
    assert blocks["commands"][-1][0] >= 185000 + 30000


def test_expired_inventory_blocks_control_even_with_fresh_pv(session, monkeypatch):
    import ess_dongle

    # Delay a routine control block past the hard configuration age.
    def slow_control(case, seed, kind, index):
        return 4000 if kind == "gradient" and index == 2 else 200

    monkeypatch.setattr(ess_dongle, "latency", slow_control)
    lab = session(policy="adaptive-blocks")
    lab.advance(23600)
    assert lab.now - lab.sample_at < 6000
    assert lab.observed is None and not lab.request(0)
    lab.advance(27700)
    assert lab.observed == 30000 and not lab.commands


def test_block_audit_does_not_consume_queued_cut_after_drift(session):
    lab = session(policy="adaptive-blocks")
    lab.advance(8100)
    lab.device.registers.values[42019] = 10
    lab.advance(8150)
    assert lab.request(0)
    lab.advance(11000)
    assert lab.state == "config-changed" and not lab.device.writes


def test_budget_never_retries_lost_ack_or_spends_a_rise_after_recovery(session):
    from write_budget import WriteBudget

    lab = started(session, case="lost-ack", budget=WriteBudget(hourly=1))
    measured_until(lab, 17000)
    assert lab.recovery == "matched"
    assert lab.summary()["budget"]["writes"] == 1
    assert not lab.request(12000)
    assert lab.request(0)
    lab.advance(23000)
    assert lab.device.writes == [9000, 0]
    assert lab.summary()["budget"]["over_budget"] == 1


def test_quota_refuses_rebound_without_delaying_a_zero_request(session):
    from write_budget import WriteBudget

    lab = started(session, budget=WriteBudget(hourly=1))
    for stamp in range(7000, 43000, 5000):
        lab.advance(stamp)
        assert lab.request(12000)
    lab.advance(45000)
    assert lab.summary()["budget"]["deferred"] >= 1
    assert lab.device.writes == [9000]
    assert lab.request(0)
    lab.advance(48000)
    assert lab.device.writes == [9000, 0]
    assert lab.summary()["confirmed"] == 2


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("trailing-byte", "invalid-reply"),
        ("wrong-transaction", "invalid-transaction"),
        ("wrong-register", "invalid-reply"),
        ("invalid-pv", "invalid-pv"),
    ],
)
def test_corrupt_response_cannot_confirm_or_retry_a_cut(
    session, monkeypatch, fault, reason
):
    lab = session(policy="adaptive-blocks")
    lab.advance(2000)
    assert lab.observed == 30000
    exchange = lab.device.exchange

    def reply(op):
        frame = exchange(op)
        if op.kind == "pv" and fault == "invalid-pv":
            return frame[:-4] + (30001).to_bytes(4, "big")
        if op.watts is None:
            return frame
        if fault == "trailing-byte":
            return frame + b"\x00"
        if fault == "wrong-transaction":
            return (op.tx - 1).to_bytes(2, "big") + frame[2:]
        if fault == "wrong-register":
            return frame[:-4] + (40125).to_bytes(2, "big") + frame[-2:]
        return frame

    monkeypatch.setattr(lab.device, "exchange", reply)
    if fault != "invalid-pv":
        assert lab.request(9000)
    lab.advance(15000)
    assert lab.state == reason and lab.observed is None
    assert not lab.request(0) and not lab.request(30000)
    lab.advance(30000)
    assert lab.confirmed == 0
    assert lab.device.writes == ([] if fault == "invalid-pv" else [9000])


@pytest.mark.parametrize("signal", [None, 0, 1, "false"])
def test_ambiguous_night_signal_does_not_cancel_verification(session, signal):
    lab = started(session)
    with pytest.raises(ValueError, match="day/night"):
        lab.night(signal)
    lab.advance(5000)
    assert lab.observed == 9000 and lab.confirmed == 1


def test_timed_adapter_requires_a_synthetic_dongle():
    from ess_timed_site import TimedModel

    with pytest.raises(ValueError, match="synthetic Smart Dongle"):
        TimedModel(object())


@pytest.mark.parametrize("drop,fast", [(2999, False), (3000, True)])
def test_load_drop_preserves_tightest_queued_request(session, drop, fast):
    from types import SimpleNamespace
    from ess_timed_site import TimedModel

    lab = session(policy="adaptive-blocks")
    model = TimedModel(lab)
    model.ownership.update(":owner")

    def meter(second, *args):
        return SimpleNamespace(grid=(5000 - (drop if second else 0), 1000, 2000))

    model.step(sample_site=meter)
    for watts in (9000, 6000, 8000):
        assert model.request(watts, sender=":owner")
    model.step(sample_site=meter)
    assert (lab.fast_until > lab.now) is fast
    lab.advance(6000)
    assert lab.device.writes == [6000]
    assert lab.observed == 6000


def test_pv_poll_does_not_renew_configuration_evidence():
    from ess_dongle import BlockAudit, AUDIT_MS

    audit = BlockAudit(1000)
    for field in audit.slots:
        audit.record(field, 0)
    assert audit.fresh(AUDIT_MS - 1)
    deadlines = audit.due.copy()
    audit.record("pv", AUDIT_MS - 1)
    assert audit.due == deadlines and not audit.fresh(AUDIT_MS)
