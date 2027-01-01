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


def test_register_confirmation_and_ac_settling_are_separate(session):
    lab = started(session)
    lab.advance(2400)
    assert lab.observed == 30000 and lab.device.writes == [9000]
    lab.advance(4000)
    assert lab.observed == 9000 and lab.physical_w == 12000
    lab.advance(6500)
    assert lab.physical_w == 9000
    assert lab.summary()["confirmed"] == 1


@pytest.mark.parametrize("fault", ["lost-ack", "slow-confirm", "late-write"])
def test_reconnect_requires_independent_evidence_and_a_fresh_tighter_cut(
    session, fault
):
    lab = started(session, case=fault)
    lab.advance(5400)
    assert not lab.request(6000)
    assert lab.observed is None
    lab.advance(17000)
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
    lab.advance(18000)
    assert lab.observed is None and not lab.request(0)
    lab.advance(30000)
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

    check = Reconciliation(Intent(100, 3000, 4000, 7000))
    assert check.observe(5000, 4000, 3999) is None
    assert check.observe(6000, 4000, 3998) is None


def test_two_recovery_samples_cannot_span_an_outage():
    from ess_dongle import Intent, Reconciliation

    check = Reconciliation(Intent(100, 30000, 4000, 7000))
    assert check.observe(5000, 4000, 3999) is None
    assert check.observe(25000, 4000, 3998) is None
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
    lab.advance(12000)
    assert lab.state == "cuts-only"
    lab.device.registers.inject("external-limit", 500)
    assert lab.request(3000)
    lab.advance(15000)
    assert lab.device.writes == [9000] and lab.state == "foreign-limit"


def test_adaptive_polling_compares_same_workload_without_changing_confirmations():
    from compare_ess_polling import trial
    from ess_dongle import POLICIES

    a, b, c = [trial(policy, "fixed", 0, 5) for policy in POLICIES]
    for result in (a, b, c):
        assert [w for t, w in result["commands"]] == [9000, 0, 10500]
        assert result["confirmed"] == 3
        assert result["cut_ms"] is not None
        assert result["reversals"] == 1
    assert b["busy_ms"] < c["busy_ms"] < a["busy_ms"]
    assert c["night_reads"] < b["night_reads"]
    assert c["fast_reads"] > a["fast_reads"]


def test_paired_sweep_reports_missing_outcomes_instead_of_zero():
    from compare_ess_polling import compare
    from ess_dongle import POLICIES

    report = compare(20, 0.5)
    assert set(report) == set(POLICIES)
    for r in report.values():
        assert sum(r["states"].values()) == 20
        assert r["cut_count"] + r["missed"] == 20
        assert r["missed"] > 0 and r["median_cut_ms"] > 0
    assert report == compare(20, 0.5)


def test_adaptive_slows_down_after_a_long_round_trip(session):
    lab = session(case="slow-read")
    lab.advance(1600)
    lab.load_drop()
    lab.advance(5000)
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
    a = started(session, case="jitter", seed=1)
    b = started(session, case="jitter", seed=1)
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
    lab.advance(18000)
    assert lab.state == "cuts-only"
    assert lab.device.writes == [9000]
