"""Automatic process restarts must preserve identity and respect a rolling budget."""

from dataclasses import replace

import pytest

from dbus_huaweisun2000_pvinverter import history, recovery
from dbus_huaweisun2000_pvinverter.device_identity import DeviceIdentity


class Clock:
    now = 10
    stopping = False

    def __init__(self):
        self.waits = []

    def run(self, ms):
        self.waits.append(ms)
        assert len(self.waits) <= 6
        self.now += ms / 1000


@pytest.fixture()
def clock(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(recovery, "STATE", tmp_path / "restart")
    monkeypatch.setattr(recovery, "monotonic", lambda: clock.now)
    return clock


DEVICE = DeviceIdentity(("lab.invalid", 502, 7), "A01", "M3", "v1", 30000)


def test_failed_discoveries_share_budget_with_repeated_stalls(clock):
    assert recovery.reserve(clock) is None
    recovery.arm(DEVICE, None)
    assert recovery.STATE.stat().st_mode & 0o077 == 0
    first = recovery.reserve(clock)
    assert clock.now == 15
    recovery.arm(DEVICE, first)
    recovery.reserve(clock)
    assert clock.now == 45
    recovery.reserve(clock)
    assert clock.now == 165
    fourth = recovery.reserve(clock)
    assert clock.now == 3615
    assert fourth.attempts == (45, 165, 3615)
    clock.now += 3600
    assert recovery.reserve(clock).attempts == (7220,)


def test_stop_during_cooldown_never_spends_attempt(clock):
    recovery.arm(DEVICE, None)
    saved = recovery.STATE.read_bytes()
    clock.run = lambda ms: setattr(clock, "stopping", True)
    assert recovery.reserve(clock) is None
    assert saved == recovery.STATE.read_bytes()


@pytest.mark.parametrize(
    "changes",
    [
        {"serial": "B02"},
        {"model": "M5"},
        {"firmware": "v2"},
        {"endpoint": ("lab.invalid", 502, 8)},
        {"endpoint": ("alt.invalid", 502, 7)},
    ],
)
def test_guard_refuses_other_device_even_if_rating_matches(clock, changes):
    recovery.arm(DEVICE, None)
    state = recovery.reserve(clock)
    with pytest.raises(ConnectionError):
        state.verify(replace(DEVICE, rating=None, **changes))
    discovered = replace(DEVICE, rating=None)
    state.verify(discovered)
    with pytest.raises(ConnectionError):
        discovered.check_rating(10000, True)
    discovered.check_rating(30000, True)


@pytest.mark.parametrize(
    "bad",
    [
        b"{}",
        b'{"version":1}',
        b"{",
        history.encode(dict(version=1, expected={}, attempts=[])),
    ],
)
def test_unreadable_handoff_never_permits_discovery_or_rapid_restart(clock, bad):
    recovery.STATE.write_bytes(bad)

    def stop(ms):
        assert ms == 60000
        clock.stopping = True

    clock.run = stop
    assert recovery.reserve(clock) is None
    assert clock.stopping
    assert recovery.STATE.read_bytes() == bad


@pytest.mark.parametrize(
    "bad",
    [
        replace(DEVICE, serial="unknown"),
        replace(DEVICE, rating=0),
        replace(DEVICE, rating=True),
    ],
)
def test_invalid_identity_cannot_arm_a_new_session(clock, bad):
    recovery.Recovery(bad).save()
    with pytest.raises(ValueError):
        recovery._load()


@pytest.mark.parametrize("stamps", [(1, 2, 3, 4), (-1,), (11,), (False,), ("1",)])
def test_reject_invalid_or_future_attempts(clock, stamps):
    recovery.Recovery(DEVICE, stamps).save()
    with pytest.raises(ValueError):
        recovery._load()


def test_stall_does_not_exit_to_an_unprotected_start_on_storage_failure(
    monkeypatch, clock
):
    real = history.replace_file

    def fail(path, raw):
        raise OSError("runtime storage full")

    def unblock(seconds):
        assert seconds == 60
        monkeypatch.setattr(history, "replace_file", real)

    monkeypatch.setattr(history, "replace_file", fail)
    monkeypatch.setattr(recovery, "sleep", unblock)
    recovery.arm(replace(DEVICE, rating=None), None)
    assert recovery.reserve(clock).expected == replace(DEVICE, rating=None)


def test_three_attempts_require_minimum_backoff_even_near_hour_boundary(clock):
    clock.now = 3600
    recovery.Recovery(DEVICE, (1, 2, 3)).save()
    assert recovery.reserve(clock).attempts == (3720,)
