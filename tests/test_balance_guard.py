"""Check against independent Quattro measurements in the offline model."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from simulate_dbus_power_limit import PowerLimitModel, DIAG, Supply  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import balance  # noqa: E402


def site(t, pv, position=1, mode=2, loads=(1000, 3000, 6000)):
    from ess_telemetry import Balance

    flow = balance(
        mode, position, loads, pv, targets=(500, -300, 1000), charge=6000, mppt=2400
    )
    mppt = (flow.mppt * 0.6, flow.mppt * 0.4)
    cross = Balance(
        position, t, t, (t, t), flow.active_in, flow.output, flow.battery, mppt
    )
    e = Evidence(
        t, (t,) * 3, flow.grid, sum(flow.grid), pv, t, 6000, 10000, flow.mppt, flow.mppt
    )
    return Supply(t, 1, 1, True, grid_w=12000, evidence=e, balance=cross)


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("mode", [1, 2])
@pytest.mark.parametrize("pv", [0, 3000, 9000, 14000])
def test_phase_and_dc_balance_both_directions(position, mode, pv):
    s = site(1, pv, position, mode)
    assert s.balance.issue(1, pv, s.evidence) is None


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("battery_w", 5000, "battery-disagreement"),
        ("battery_w", float("nan"), "invalid-balance"),
        ("battery_tick", 0, "stale-balance"),
        ("ve_tick", 2, "stale-balance"),
        ("mppt_ticks", (1, 0), "stale-balance"),
        ("mppt_w", (0, 0), "mppt-disagreement"),
        ("mppt_w", (-1, 2401), "invalid-balance"),
        ("output", (0, 0, 0), "battery-disagreement"),
        ("active_in", (0, 0), "invalid-balance"),
        ("position", True, "invalid-balance"),
    ],
)
def test_single_untrustworthy_input(field, value, reason):
    s = site(1, 9000)
    assert replace(s.balance, **{field: value}).issue(1, 9000, s.evidence) == reason


@pytest.mark.parametrize("position", [1, 2])
def test_fresh_stamps_with_frozen_phases_and_unchanged_total(position):
    s = site(2, 9000, position)
    a, b, c = s.evidence.phases
    frozen = replace(s.evidence, phases=(a + 700, b - 700, c))
    assert frozen.issue(2, 9000, 30000, grid=True) is None
    assert s.balance.issue(2, 9000, frozen) == "phase-disagreement"


@pytest.mark.parametrize("fault", ["missing", "battery", "frozen", "mppt"])
def test_fault_cancels_proposal_then_needs_three_new_requests(fault):
    m = PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        check_balance=True,
        device_ttl=90,
    )

    def step(t, power, available):
        s = site(t, power)
        if t != 2:
            return s
        if fault == "missing":
            return replace(s, balance=None)
        if fault == "battery":
            return replace(
                s, balance=replace(s.balance, battery_w=s.balance.battery_w - 1000)
            )
        if fault == "mppt":
            return replace(s, balance=replace(s.balance, mppt_ticks=(1, 2)))
        older = site(t, power, loads=(1000, 3000, 1000))
        return replace(s, evidence=older.evidence)

    m.step(sample_site=step)
    for t in range(1, 7):
        ok = m.request(6000 if t == 1 else 9000)
        assert ok == (t != 3)
        m.step(sample_site=step)
        assert m.paths[DIAG + "CommandWatts"] == {1: 6000, 2: 0, 6: 9000}.get(t)
        if t == 2:
            assert m.paths[DIAG + "Evidence"] != "valid"


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("mode", [1, 2])
def test_retimed_meter_contradicts_three_quattros(position, mode):
    from simulate_telemetry_faults import balance_sample

    previous = balance_sample("healthy", 7, 9000, None, position, mode)
    for fault in (
        "fresh-frozen",
        "phase-swap",
        "stale-mppt",
        "battery-drift",
        "ve-and-meter",
    ):
        s = balance_sample(fault, 8, 9000, previous.evidence, position, mode)
        assert s.evidence.issue(8, 9000, 30000, grid=True) is None
        assert s.balance.issue(8, 9000, s.evidence)
    healthy = balance_sample("healthy", 8, 9000, previous.evidence, position, mode)
    assert healthy.balance.issue(8, 9000, healthy.evidence) is None


def test_balance_cannot_run_without_checked_source():
    with pytest.raises(ValueError):
        PowerLimitModel(check_balance=True)


def test_small_per_phase_error_can_hide_larger_total():
    s = site(1, 9000)
    e = replace(
        s.evidence,
        phases=tuple(p + 20 for p in s.evidence.phases),
        meter_w=s.evidence.meter_w + 60,
    )
    assert s.balance.issue(1, 9000, e) == "grid-disagreement"


def test_ac_in_feedback_cannot_authorize_an_ac_out_limit():
    from ess_feedback import Feedback

    model = PowerLimitModel(
        source_policy=True, dongle_guard=True, check_inputs=True, check_balance=True
    )
    model.step(supply=site(0, 12000))
    assert model.request(6000)
    observation = site(1, 12000)
    feedback = Feedback(
        1, 2, 2, 12000, 12000, observation.evidence.phases, 0, 50, True, True
    )
    model.step(supply=replace(observation, feedback=feedback))
    assert model.paths[DIAG + "Evidence"] == "position-disagreement"
    assert model.paths[DIAG + "CommandWatts"] == 0
    assert not model.request(12000)


def test_ac_out_feedback_alone_cannot_substitute_for_missing_meter_evidence():
    from ess_feedback import Feedback

    feedback = Feedback(1, 1, 1, 12000, 12000, (0, 0, 0), 0, 50, True, True)
    sample = Supply(1, 1, 1, True, grid_w=12000, feedback=feedback)
    assert sample.feedback_issue(1) == "missing-evidence"
