"""Boundary cases for the isolated controller. No sockets or live data."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ess_telemetry import Evidence  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, Supply, DIAG  # noqa: E402
from simulate_smart_dongle import _Registers  # noqa: E402
from ess_watchdog import DEVICE_TIMERS  # noqa: E402


def model(ttl=90, delay=1):
    return PowerLimitModel(
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        device_ttl=ttl,
        readback_delay=delay,
    )


def tick(m, *, online=True, charge=3000, source=(1, 1), **changes):
    t = m.second + 1
    data = Evidence(t, (t,) * 3, (-100, 100, 0), 0, m.inverter.power, t, charge, 6000)
    m.step(
        online=online,
        supply=Supply(
            t,
            *source,
            True,
            grid_w=9000,
            island_w=3000,
            evidence=replace(data, **changes),
        ),
    )
    return m.paths[DIAG + "CommandWatts"]


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"meter_tick": 1}, "stale-meter"),
        ({"meter_tick": 3}, "stale-meter"),
        ({"phase_ticks": (2, 1, 2)}, "stale-phase"),
        ({"phase_ticks": (1, 2, 2)}, "stale-phase"),
        ({"phase_ticks": (2, 2, 1)}, "stale-phase"),
        ({"phase_ticks": (2, 2)}, "stale-phase"),
        ({"phase_ticks": (2, False, 2)}, "stale-phase"),
        ({"meter_w": 51}, "meter-disagreement"),
        ({"phases": (0, 0, float("inf"))}, "invalid-meter"),
        ({"phases": (0,)}, "invalid-meter"),
        ({"bms_tick": 1}, "stale-bms"),
        ({"charge_w": -1}, "invalid-bms"),
        ({"charge_w": False}, "invalid-bms"),
        ({"charge_w": float("nan")}, "invalid-bms"),
        ({"pv_estimate_w": 0}, "pv-disagreement"),
        ({"pv_estimate_w": -1}, "invalid-pv"),
        ({"load_cap_w": True}, "invalid-load"),
        ({"load_cap_w": 30001}, "invalid-load"),
    ],
)
def test_fault_revokes_queued_rise_requires_three_new_calls(changes, reason):
    m = model()
    tick(m)
    assert m.request(9000) and tick(m) == 9000
    assert m.request(30000)
    assert tick(m, **changes) == 0
    assert m.paths[DIAG + "Evidence"] == reason
    assert not m.request(30000)
    assert tick(m) is None
    for i in range(3):
        assert m.request(9000)
        assert tick(m) == (9000 if i == 2 else None)


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
@pytest.mark.parametrize("offline", [False, True])
def test_zero_charge_budget_is_enforced_even_without_new_proposal(ttl, offline):
    m = model(ttl)
    tick(m)
    assert m.request(9000) and tick(m) == 9000
    if offline:
        tick(m, online=False)
        assert tick(m, charge=0) is None
        assert m.paths[DIAG + "State"] == "checking"
    assert tick(m, charge=0) == 6000
    for _ in range(15):
        assert tick(m, charge=0) in (None, 6000)


@pytest.mark.parametrize("delay", [1, 2, 3])
def test_charge_cut_never_loosens_a_lower_pending_request(delay):
    m = model(delay=delay)
    tick(m)
    assert m.request(9000) and tick(m) == 9000
    assert m.request(0)
    cuts = [tick(m, charge=0) for _ in range(5)]
    assert cuts[delay - 1] == 0
    assert set(cuts) == {0, None}


@pytest.mark.parametrize("source,expected", [((240, 240), 3000), ((2, 0), 0)])
def test_island_or_generator_does_not_depend_on_grid_meter(source, expected):
    m = model()
    tick(m)
    assert tick(m, source=source, phase_ticks=None, meter_tick=None) == expected


def test_unavailable_evidence_and_untrusted_serial_are_different():
    m = model()
    m.step(supply=Supply(0, 1, 1, True, grid_w=9000))
    assert m.paths[DIAG + "Evidence"] == "missing-evidence"
    assert m.paths[DIAG + "CommandWatts"] == 0
    assert (
        m.supervisor.tick(
            1, 0, 0, source="generator", power=12000, identity_ok=False
        ).command_watts
        is None
    )
    assert (
        m.supervisor.tick(2, 0, 0, source="generator", power=12000).state
        == "identity-mismatch"
    )


@pytest.mark.parametrize("mode", ["write", "read", "disconnect", "retain"])
@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
def test_partial_read_does_not_extend_lease(mode, ttl):
    r = _Registers(30000, 12000, 5, ttl, False, 1, mode)
    assert r.write(40126, 9000) == 0
    r.advance()
    r.inject("missing-limit", ttl + 1)
    for _ in range(ttl - 1):
        assert r.respond(bytes.fromhex("03 9cbe 0002")) == bytes([131, 4])
        r.advance()
    assert r.read(40126) == (30000 if mode in ("write", "read") else 9000)


def test_invalid_timer_and_incompatible_options():
    for mode in ("bad", None, True):
        with pytest.raises(ValueError):
            _Registers(30000, 12000, 5, 90, False, 1, mode)
    with pytest.raises(ValueError):
        _Registers(30000, 12000, 5, 90, True, 1, "read")
    with pytest.raises(ValueError):
        PowerLimitModel(check_inputs=True)
