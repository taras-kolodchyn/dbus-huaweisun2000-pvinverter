"""ESS DONGLE RESPONSE simulations."""

import pytest
from driver_lab.dongle import measured_until, started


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
