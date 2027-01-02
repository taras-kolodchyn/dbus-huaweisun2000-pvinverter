"""Opt-in protections for the synthetic source policy. No transport required."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from ess_source_recovery import SourceRecovery  # noqa: E402
from ess_watchdog import DEVICE_TIMERS  # noqa: E402
from simulate_dbus_power_limit import DIAG, LIMIT, PowerLimitModel, Supply  # noqa: E402


def controller(ttl):
    sup = SourceRecovery("lab", 30000, ttl, dongle_guard=True)
    assert sup.tick(0, 9000, 30000, source="grid", power=12000).command_watts == 9000
    return sup


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
@pytest.mark.parametrize("gradient", [0.5, 5])
def test_slow_ramp_and_repeated_disconnects_do_not_reset_renewal_clock(ttl, gradient):
    m = PowerLimitModel(
        source_policy=True, dongle_guard=True, device_ttl=ttl, gradient=gradient
    )
    commands = []
    for t in range(601):
        offline = t >= 12 and t % 5 in (2, 3)
        if t % 5 == 1:
            m.request(9000)
        m.step(online=not offline, supply=Supply(t, 1, 1, True, grid_w=9000))
        assert m.paths[DIAG + "State"] not in ("ac-stalled", "conflict")
        if offline:
            assert m.paths[LIMIT] is m.pv is None
        if m.paths[DIAG + "CommandWatts"] is not None:
            assert not offline and m.paths[DIAG + "CommandWatts"] == 9000
            commands.append(t)
        if t >= 2:
            assert m.inverter.limit == 9000
    assert m.inverter.power == 9000
    assert commands[0] == 1
    # At exactly 60 s the lease must be aligned with a fresh request.
    # The 3 s release margin applies even after a planner restart.
    minimum = {10: 5, 30: 15, 60: 3, 90: 31, 120: 61}[ttl]
    assert all(b - a >= minimum for a, b in zip(commands, commands[1:]))
    if ttl == 60:
        assert commands[:5] == [1, 6, 11, 15, 20]


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
def test_stall_latches_across_renewals_disconnects_and_repeated_setvalues(ttl):
    sup = controller(ttl)
    for t in range(1, 13):
        plan = sup.tick(t, 9000, 9000, source="grid", power=12000 + t % 3)
        assert plan.state != "ac-stalled"
    for t in range(13, 250):
        online = t % 7 != 0
        plan = sup.tick(t, 9000, 9000 if online else None, source="grid", power=12000)
        assert plan.state == ("ac-stalled" if online else "offline")
        assert plan.command_watts is None
        assert sup.planner is None


@pytest.mark.parametrize("invalid", [True, -1, None, float("nan"), 30001, "9000"])
def test_invalid_output_cannot_authorize_a_command(invalid):
    sup = controller(90)
    plan = sup.tick(1, 0, 9000, source="generator", power=invalid)
    assert plan.state == "conflict" and plan.command_watts is None


def test_missing_seconds_do_not_count_as_observed_stall_or_reset_evidence():
    sup = controller(90)
    for t in range(1, 10):
        sup.tick(t, 9000, 9000, source="grid", power=12000)
    sup.tick(10, None, None, source="unknown")
    assert sup.tick(50, None, 9000, source="grid", power=12000).state == "checking"
    for t in range(51, 54):
        assert sup.tick(t, 9000, 9000, source="grid", power=12000).state != "ac-stalled"
    assert sup.tick(54, 9000, 9000, source="grid", power=12000).state == "ac-stalled"


def test_one_read_per_reconnect_is_never_enough_to_send():
    sup = controller(90)
    for t in range(1, 200):
        p = sup.tick(
            t, 0, 9000 if t % 2 == 0 else None, source="generator", power=12000
        )
        assert p.command_watts is None


def test_dongle_guard_needs_source_policy():
    with pytest.raises(ValueError, match="requires source"):
        PowerLimitModel(dongle_guard=True)
