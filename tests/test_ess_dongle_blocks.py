"""ESS DONGLE BLOCKS simulations."""

import pytest
from driver_lab.dongle import measured_until, started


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
