"""Virtual time checks. These tests must not open a socket."""

from pathlib import Path
import socket
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


def simulate(*args, **kwargs):
    from simulate_dongle_latency import simulate as run

    return run(*args, **kwargs)


def test_priority_does_not_interrupt_the_active_read(monkeypatch):
    monkeypatch.setattr(
        socket, "socket", lambda *a, **kw: pytest.fail("unexpected socket")
    )
    fifo = simulate("fixed", priority=False, trace=True)
    urgent = simulate("fixed", trace=True)
    assert fifo["queue_ms"] == 550
    assert urgent["queue_ms"] == 150
    assert urgent["accepted_ms"] == 250
    assert urgent["ack_ms"] == 350
    assert urgent["confirmed_ms"] == 1550
    assert urgent["zero_ms"] == 10250
    assert urgent["energy_10s_wh"] < fifo["energy_10s_wh"]
    assert urgent["writes"] == [0]
    assert urgent["reconnects"] == urgent["late_replies"] == 0
    assert urgent["state"] == "confirmed"


@pytest.mark.parametrize("gradient,arrival", [(0.5, 82250), (5, 10250)])
def test_transport_and_ramp_are_independent(gradient, arrival):
    r = simulate("fixed", gradient=gradient)
    assert r["accepted_ms"] == 250 and r["ramp_start_ms"] == 2250
    assert r["zero_ms"] == arrival
    assert r["energy_10s_wh"] == pytest.approx(
        (12000 * 10 - 0.5 * gradient * 300 * 7.75**2) / 3600, abs=0.0001
    )


def test_queued_normal_limit_is_superseded_and_cannot_reappear():
    r = simulate("slow-read", trace=True)
    assert r["writes"] == [0]
    assert r["queue_ms"] == 3750
    assert r["suppressed"] >= 2
    assert r["confirmed_ms"] > 3000 and r["state"] == "confirmed"


def test_timeout_reconnect_and_ignore_old_session_despite_reused_id():
    r = simulate("late-read", trace=True)
    assert r["timeouts"] == r["late_replies"] == r["reconnects"] == 1
    assert r["writes"] == [0] and r["state"] == "confirmed"
    sent = [
        (x["epoch"], x["tx"], x["kind"]) for x in r["trace"] if x["event"] == "send"
    ]
    assert sent[0][:2] == (0, 1)
    fresh = [kind for epoch, tx, kind in sent if epoch == 1]
    assert fresh[:4] == ["identity", "recheck", "recheck", "urgent"]
    assert r["accepted_ms"] >= 5000 + 2000 - 250


@pytest.mark.parametrize(
    "case,reason", [("replacement", "identity-mismatch"), ("foreign", "foreign-limit")]
)
def test_new_session_checks_device_and_preexisting_limit(case, reason):
    r = simulate(case)
    assert r["state"] == reason and r["reconnects"] == 1
    assert not r["writes"] and r["accepted_ms"] is None


def test_disconnected_while_monitoring_requires_revalidation():
    r = simulate("link-loss")
    assert r["reconnects"] == 1 and r["state"] == "confirmed"
    assert r["writes"] == [0] and r["accepted_ms"] > 2500


def test_no_retry_or_false_confirmation_on_lost_write():
    r = simulate("late-write")
    assert r["writes"] == [0] and r["accepted_ms"] is not None
    assert r["late_replies"] == 1 and r["timeouts"] == 1
    assert r["state"] == "ambiguous-write"
    assert r["ack_ms"] is None and r["confirmed_ms"] is None


def test_inflight_command_must_be_confirmed_before_next_write():
    r = simulate("inflight")
    assert r["writes"] == [9000, 0]
    assert r["queue_ms"] >= 1000 and r["state"] == "confirmed"
    assert r["confirmed_ms"] > r["ack_ms"]


def test_link_loss_during_ordinary_write_never_sends_another_one():
    r = simulate("drop-write")
    assert r["writes"] == [9000] and r["state"] == "ambiguous-write"
    assert r["accepted_ms"] is None and r["zero_ms"] is None


def test_confirm_timeout_does_not_convert_into_success():
    r = simulate("slow-confirm")
    assert r["state"] == "confirmation-timeout"
    assert r["ack_ms"] is not None and r["confirmed_ms"] is None
    assert r["writes"] == [0]


def test_jitter_is_seeded_bounded_and_stable_across_policies():
    r = simulate("jitter", seed=42, trace=True)
    assert r == simulate("jitter", seed=42, trace=True)
    assert r != simulate("jitter", seed=43, trace=True)

    def first_delays(result):
        delays = {}
        for row in result["trace"]:
            if row["event"] == "send":
                assert 50 <= row["rtt_ms"] <= 10000
                delays.setdefault(row["kind"], row["rtt_ms"])
        return delays

    left = first_delays(r)
    right = first_delays(simulate("jitter", seed=42, trace=True, priority=False))
    assert left["pv"] == right["pv"]
    assert all(left[k] == right[k] for k in left.keys() & right.keys())


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(gradient=0),
        dict(priority=1),
        dict(seed=True),
        dict(timeout_ms=-1),
        dict(timeout_ms=0),
        dict(response_delay=11),
    ],
)
def test_invalid_inputs(kwargs):
    with pytest.raises(ValueError):
        simulate("fixed", **kwargs)


def test_summary_keeps_unconfirmed_runs_out_of_percentiles():
    from simulate_dongle_latency import compare

    result = compare(50, seed=28)
    for policy in ("priority", "fifo"):
        report = result[policy]
        assert sum(report["states"].values()) == 50
        assert report["confirmed_ms"]["count"] == report["states"]["confirmed"]
        assert report["confirmed_ms"]["count"] < 50
        assert report["accepted_ms"]["p95"] >= report["accepted_ms"]["p50"]


@pytest.mark.parametrize("case", ["inflight", "fixed", "slow-read", "late-read"])
def test_verification_reserves_the_next_transaction(case):
    r = simulate(case, trace=True)
    sent = [x["kind"] for x in r["trace"] if x["event"] == "send"]
    for i, kind in enumerate(sent):
        if kind in ("normal", "urgent"):
            assert sent[i + 1] == "verify"


def test_undelivered_write_does_not_apply_after_reconnect():
    r = simulate("late-write", timeout_ms=1500)
    assert r["state"] == "ambiguous-write"
    assert not r["writes"] and r["ack_ms"] is None
    assert r["energy_10s_wh"] == pytest.approx(12000 * 10 / 3600, abs=0.00001)


def test_ambiguous_outcomes_stay_visible_even_without_any_confirmation():
    from simulate_dongle_latency import summarize

    summary = summarize([simulate("late-write"), simulate("slow-confirm")])
    assert summary["confirmed_ms"] == dict(count=0, p50=None, p95=None, max=None)
    assert summary["missed_3s"] == 2


def test_retry_never_overrides_foreign_state_or_reuses_a_write():
    for seed in range(150):
        for priority in (True, False):
            r = simulate("jitter", seed=seed, priority=priority, trace=True)
            issued = [
                x for x in r["trace"] if x["event"] == "send" and x["kind"] == "urgent"
            ]
            assert len(issued) <= 1
            assert r["writes"] in ([], [0], [9000], [9000, 0])
            if r["confirmed_ms"] is not None:
                assert r["accepted_ms"] < r["ack_ms"] < r["confirmed_ms"]
                assert r["confirmed_ms"] - r["queue_ms"] < 3000
            assert 0 <= r["energy_10s_wh"] <= 33.33334


def test_old_ack_does_not_complete_an_identical_new_transaction():
    from simulate_dongle_latency import Bench, Device, Exchange, _frame

    bench = Bench(Device(5, 2, False), "fixed", 0, True, 5000, True)
    old = Exchange("urgent", 0, 1, 0, 9000)
    fresh = Exchange("urgent", 1, 1, 8900, 200)
    bench.active = fresh
    bench.epoch = 1
    bench.now = 9000
    bench.receive(old, _frame(1, old.request()[:5]))
    assert bench.active == fresh and bench.ack_ms is None and bench.late == 1


def test_equal_deadline_never_counts_as_timely_ack():
    r = simulate("fixed", timeout_ms=200)
    assert r["ack_ms"] is None and r["confirmed_ms"] is None
    assert r["timeouts"] and not r["writes"]


def test_report_includes_explicit_simulation_assumptions():
    from simulate_dongle_latency import compare

    r = compare(10, seed=12, gradient=0.5, timeout_ms=3500, response_delay=3)
    assert r["gradient"] == 0.5 and r["timeout_ms"] == 3500
    assert r["response_delay_s"] == 3
    assert (
        r["paired_acceptance"]["faster"]
        + r["paired_acceptance"]["slower"]
        + r["paired_acceptance"]["equal"]
        + r["paired_acceptance"]["missing"]
        == 10
    )


@pytest.mark.parametrize("seed", [421, 603, 697, 894, 975])
def test_slow_ramp_includes_long_queue_tail(seed):
    r = simulate("jitter", priority=False, seed=seed, gradient=0.5)
    assert r["zero_ms"] == r["accepted_ms"] + 82000
