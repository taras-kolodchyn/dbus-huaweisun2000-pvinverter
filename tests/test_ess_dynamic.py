"""Synthetic closed-loop disturbances, DC limits and solar response estimation."""

from pathlib import Path
import random
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ess_response import calibration_trace as steps, identify  # noqa: E402
from ess_site import point, events  # noqa: E402
from ess_feedback import Feedback, VEBus, placement_room  # noqa: E402
from quattro_balance import (  # noqa: E402
    CAPACITY_WS,
    PHASES,
    ZERO,
    QuattroBank,
    balance,
    summarize,
)
from simulate_dbus_power_limit import PowerLimitModel  # noqa: E402


def commands(bank, t, watts=0):
    for path in PHASES:
        bank.receive(t, path, watts)


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("mode", (1, 2))
@pytest.mark.parametrize("soc", (20, 20.00001, 85, 99.99999, 100))
@pytest.mark.parametrize("priority", ("ac", "mppt"))
def test_energy_accounting_and_limits_across_both_profiles(pos, mode, soc, priority):
    bank = QuattroBank(soc, priority)
    frames = []
    for t in range(240):
        x = point("bms", t) if t < 80 else point("house", t - 80)
        if t % 3 == 0:
            commands(bank, t, (x.available / 3 if pos == 2 else 0) + 50)
        flow = bank.step(
            t,
            mode,
            pos,
            x.loads,
            x.available,
            ccl=x.ccl,
            dcl=x.dcl,
            mppt=x.mppt,
            connected=x.connected,
        )
        assert 20 - 1e-9 <= bank.soc <= 100 + 1e-9
        assert -bank.discharge_limit - 1e-6 <= flow.battery <= bank.charge_limit + 1e-6
        assert 0 <= flow.mppt <= x.mppt
        assert sum(flow.grid) + x.available + flow.mppt == pytest.approx(
            sum(x.loads) + flow.battery + flow.loss, abs=1e-6
        )
        if not x.connected:
            assert not bank.active and flow.converter == ZERO
            assert flow.battery == flow.mppt == 0
        frames.append(flow)
    totals = summarize(frames)
    assert (bank.energy_ws - bank.initial_ws) / 3600 == pytest.approx(
        totals["battery_charge_wh"] - totals["battery_discharge_wh"], abs=0.00011
    )


@pytest.mark.parametrize("mode", (1, 2))
@pytest.mark.parametrize("pos", (1, 2))
def test_zero_charge_at_14kw_immediately_changes_flow(mode, pos):
    bank = QuattroBank(80)
    commands(bank, 3, 14000 / 3 if pos == 2 else 0)
    a = bank.step(4, mode, pos, (2000, 3000, 4000), 14000, ccl=200)
    b = bank.step(5, mode, pos, (2000, 3000, 4000), 14000, ccl=0, mppt=4000)
    assert a.battery == pytest.approx(4750)
    assert b.battery == b.mppt == 0
    assert sum(b.grid) == pytest.approx(-5000)


@pytest.mark.parametrize("pos", (1, 2))
def test_priority_cannot_double_count_charge_headroom(pos):
    flows = [
        balance(
            1,
            pos,
            (1000,) * 3,
            9000,
            (3000 if pos == 2 else 0,) * 3,
            charge=5000,
            mppt=4000,
            priority=prio,
        )
        for prio in ("mppt", "ac")
    ]
    assert [f.battery for f in flows] == pytest.approx([5000, 5000])
    assert [f.mppt for f in flows] == pytest.approx([4000, 0])
    assert sum(flows[0].grid) < sum(flows[1].grid)


def test_disconnected_bank_requires_complete_new_triplet():
    b = QuattroBank(50)
    commands(b, 0)
    args = (2, 1, (1000,) * 3, 0)
    assert b.step(0, *args).battery < 0
    b.receive(1, PHASES[0], 0)
    assert b.step(1, *args, connected=False).battery == 0
    for p in PHASES[1:]:
        b.receive(2, p, 0)
    assert b.step(2, *args).battery == 0
    commands(b, 3)
    assert b.step(3, *args).battery < 0


@pytest.mark.parametrize("soc", [0, 19.99, 100.1, True, float("nan"), float("inf")])
def test_bad_initial_soc(soc):
    with pytest.raises(ValueError):
        QuattroBank(soc)


@pytest.mark.parametrize("field", ["mppt", "ccl", "dcl"])
@pytest.mark.parametrize("value", [-1, None, True, float("nan"), float("inf")])
def test_bad_dc_input_does_not_change_energy(field, value):
    b = QuattroBank()
    with pytest.raises(ValueError):
        b.step(0, 1, 1, ZERO, 0, **{field: value})
    assert b.energy_ws == CAPACITY_WS


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("mode", (1, 2))
@pytest.mark.parametrize("priority", ("mppt", "ac"))
def test_dc_preview_respects_phase_or_net_target(pos, mode, priority):
    rng = random.Random(3900 + pos * 10 + mode)
    rises = 0
    for i in range(250):
        load = tuple(rng.randrange(9000) for _ in range(3))
        pv = rng.randrange(12000)
        targets = tuple(rng.randrange(1500) + (pv / 3 if pos == 2 else 0) for _ in load)
        charge, discharge, mppt = (
            rng.randrange(10000),
            rng.randrange(16000),
            rng.randrange(5000),
        )

        def flow(w):
            return balance(
                mode,
                pos,
                load,
                w,
                targets,
                discharge,
                charge=charge,
                mppt=mppt,
                priority=priority,
            )

        f = flow(pv)
        ve = VEBus(
            i, 1, f.active_in, f.output, targets, discharge, charge, mppt, priority
        )
        sample = Feedback(
            i, pos, mode, pv, 14000, f.grid, f.battery, 50, True, True, ve
        )
        margin = (sum(f.grid) if mode == 1 else min(f.grid) * 3) - 50
        step = placement_room(sample, min(600, int(margin)), 30000)
        assert 0 <= step <= 600
        if step:
            rises += 1
            projected = flow(pv + step)
            assert (
                sum(projected.grid) if mode == 1 else 3 * min(projected.grid)
            ) >= 50 - 1e-6
    assert rises > 30


def test_weather_and_event_energy():
    model = PowerLimitModel(gradient=5)
    rows = []
    for t in range(159):
        x = point("house", t)
        model.step(available=x.available)
        power = model.pv["/Ac/Power"]
        assert power <= x.available
        rows.append(
            dict(pv_w=power, grid_w=[w - power / 3 for w in x.loads], battery_w=0)
        )
    assert rows[60]["pv_w"] == 2000 and rows[105]["pv_w"] == 1000
    assert rows[68]["pv_w"] == 2000 and rows[69]["pv_w"] == 3500
    assert rows[90]["pv_w"] == 14000
    sections = events("house", rows)
    assert sum(x["seconds"] for x in sections) == 158
    assert sum(x["net_export_wh"] for x in sections) == pytest.approx(
        sum(max(0, -sum(x["grid_w"])) for x in rows[1:]) / 3600, abs=0.001
    )
    assert next(x for x in sections if x["start"] == 90)["peak_export_w"] == 11000


@pytest.mark.parametrize("value", [-1, True, 30001, float("inf"), float("nan")])
def test_invalid_sun_does_not_advance_clock(value):
    model = PowerLimitModel()
    with pytest.raises(ValueError):
        model.step(available=value)
    assert model.second == -1


@pytest.mark.parametrize("rate", (0.5, 1, 2, 5))
@pytest.mark.parametrize("delay", (0, 1, 2, 4.5))
@pytest.mark.parametrize("readback", (1, 3))
def test_identify_both_directions_independently_of_register_delay(
    rate, delay, readback
):
    report = identify(steps(rate, delay, readback, (3000, 12000) * 3))
    assert report["counts"] == {"settled": 6}
    for metrics in report["directions"].values():
        assert metrics["pct_per_s"] == rate
        assert metrics["w_per_s"] == 300 * rate
        assert metrics["delay_s"] == delay
        assert metrics["confidence"] == "repeated"
    for leg in report["steps"]:
        assert leg["readback_s"] == readback
        assert leg["first_motion_s"] == int(delay) + 1


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("stuck", "no-response"),
        ("stalled", "stalled"),
        ("ack", "no-ack"),
        ("cloud", "sun-changed"),
        ("lost", "missing-sample"),
        ("gap", "missing-sample"),
        ("conflict", "limit-changed"),
        ("pending", "unconfirmed"),
        ("overlap", "superseded"),
        ("wrong-way", "unexpected-motion"),
        ("invalid", "invalid"),
        ("limited", "solar-limited"),
        ("renew", "renewal"),
        ("no-end", "incomplete"),
        ("baseline", "moving-baseline"),
    ],
)
def test_ambiguous_steps_cannot_train_the_estimate(fault, reason):
    rows = steps(targets=(3000,), stuck=fault == "stuck")
    if fault == "stalled":
        for r in rows[5:]:
            r["pv_w"] = 10500
    elif fault == "ack":
        rows[1]["result"] = "lost-ack"
    elif fault == "cloud":
        rows[4]["available_w"] = 13000
    elif fault == "lost":
        rows[5]["bms_connected"] = False
    elif fault == "gap":
        del rows[5]
    elif fault == "conflict":
        rows[5]["readback_w"] = 3001
    elif fault == "pending":
        for r in rows[2:]:
            r["readback_w"] = 30000
    elif fault == "overlap":
        rows[5].update(command_w=2900, result="ack")
    elif fault == "wrong-way":
        rows[5]["pv_w"] = 11900
    elif fault == "invalid":
        rows[1]["pv_w"] = float("nan")
    elif fault == "limited":
        rows[1]["command_w"] = 15000
    elif fault == "renew":
        rows[1]["command_w"] = 30000
    elif fault == "no-end":
        rows = rows[:6]
    elif fault == "baseline":
        rows[0]["pv_w"] = 10500
    report = identify(rows)
    assert report["steps"][0]["status"] == reason
    assert all(d["fitted"] == 0 for d in report["directions"].values())


@pytest.mark.parametrize(
    "power",
    [
        (9000, 7500, 6000, 4500, 3000),  # First step exceeds the fitted rate.
        (10500, 9000, 6500, 4500, 3000),  # Interior slopes disagree.
    ],
)
def test_settling_without_consistent_motion_cannot_train_the_rate(power):
    rows = steps(targets=(3000,), delay=0)
    for row, watts in zip(rows[2:], power):
        row["pv_w"] = watts
    result = identify(rows)
    assert result["counts"] == {"settled": 1}
    assert "w_per_s" not in result["steps"][0]
    assert result["directions"]["down"]["fitted"] == 0


def test_tiny_fast_move_does_not_fabricate_a_rate():
    result = identify(steps(targets=(11900,), readback=6))
    assert result["steps"][0]["settled_s"] == 3
    assert result["steps"][0]["readback_s"] == 6
    assert result["directions"]["down"]["confidence"] == "insufficient"


def test_mixed_response_has_no_recommended_rate():
    report = identify(steps(0.5) + steps(5))
    for metrics in report["directions"].values():
        assert metrics["confidence"] == "mixed"
        assert "pct_per_s" not in metrics


def test_ignore_setpoints_received_during_bms_loss_until_fresh_commands():
    bank = QuattroBank(70)
    args = (1, 2, (3000,) * 3, 0)
    commands(bank, 0)
    bank.step(0, *args, connected=False)
    commands(bank, 1)
    assert bank.step(1, *args).battery == 0
    assert not bank.active
    commands(bank, 2)
    assert bank.step(2, *args).battery < 0


@pytest.mark.parametrize("rate", (0.5, 5))
def test_interrupted_change_only_has_a_provisional_rate(rate):
    rows = steps(rate, targets=(3000,))
    rows[6].update(command_w=2500, result="ack")
    report = identify(rows)
    first = report["steps"][0]
    assert first["status"] == "superseded"
    assert first["provisional"]["pct_per_s"] == rate
    assert first["provisional"]["delay_s"] == 2
    assert "settled_s" not in first
    assert report["directions"]["down"]["fitted"] == 0


@pytest.mark.parametrize("pos", (1, 2))
@pytest.mark.parametrize("change", ("ccl", "dcl", "mppt", "offline"))
def test_dc_change_restarts_rise_history_and_tighter_request_still_wins(pos, change):
    from ess_feedback import ResponseGuard

    bank = QuattroBank(75)
    guard = ResponseGuard(30000, placement=True)
    args = (2, pos, (2000, 3000, 4000), 6000)
    for t in range(5):
        commands(bank, t, 200 + (2000 if pos == 2 else 0))
        ccl = 0 if t >= 3 and change == "ccl" else 100
        dcl = 100 if t >= 3 and change == "dcl" else 320
        mppt = 100 if t >= 3 and change == "mppt" else 0
        connected = not (t >= 3 and change == "offline")
        f = bank.step(t, *args, ccl=ccl, dcl=dcl, mppt=mppt, connected=connected)
        ve = VEBus(
            t,
            1,
            f.active_in,
            f.output,
            bank.commands[-1][1],
            bank.discharge_limit,
            bank.charge_limit,
            mppt,
        )
        sample = Feedback(
            t, pos, 2, 6000, 12000, f.grid, f.battery, 50, True, bank.active, ve
        )
        request = 0 if t == 4 else 8000
        assert guard.filter(t, request, 6000, 6000, 6000, sample, False) == min(
            6000, request
        )


@pytest.mark.parametrize("value", [-1, True, 11, 2.5])
def test_invalid_ac_delay_rejected(value):
    with pytest.raises(ValueError):
        PowerLimitModel(response_delay=value)
