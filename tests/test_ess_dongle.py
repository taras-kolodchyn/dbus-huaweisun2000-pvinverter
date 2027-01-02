"""ESS DONGLE simulations."""

import pytest
from driver_lab.dongle import measured_until, started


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
