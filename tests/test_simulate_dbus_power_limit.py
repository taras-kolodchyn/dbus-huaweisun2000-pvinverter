"""Exercise the private service's virtual clock without GLib or any bus."""

from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from simulate_dbus_power_limit import (  # noqa: E402
    DIAG,
    LIMIT,
    PHASE_POWERS,
    PowerLimitModel,
)


@pytest.mark.parametrize("gradient,seconds", [(0.5, 20), (5, 2)])
def test_request_readback_and_pv_are_separate(gradient, seconds):
    model = PowerLimitModel(gradient=gradient)
    assert not model.request(9000)
    assert model.paths[LIMIT] is model.pv is None
    model.step()
    assert model.request(9000.9)
    model.step()
    assert model.paths[DIAG + "RequestWatts"] == 9000.9
    assert (
        model.paths[DIAG + "TargetWatts"] == model.paths[DIAG + "CommandWatts"] == 9000
    )
    assert model.paths[LIMIT] == 30000
    assert model.pv["/Ac/Power"] == 12000
    assert LIMIT not in model.pv
    for elapsed in range(1, seconds + 1):
        model.step()
        assert model.paths[LIMIT] == 9000
        assert (model.pv["/Ac/Power"] == 9000) == (elapsed == seconds)
        assert sum(model.pv[path] for path in PHASE_POWERS) == model.pv["/Ac/Power"]


@pytest.mark.parametrize(
    "bad", [-1, 30001, True, "100", None, float("nan"), float("inf")]
)
def test_only_valid_calls_renew_deadline_and_fallback_obeys_ceiling(bad):
    model = PowerLimitModel(ceiling=11000)
    model.step()
    for second in range(1, 67):
        if second in (1, 6):
            assert model.request(0)
        if second == 62:
            assert not model.request(bad)
        model.step()
        if 1 < second < 64:
            assert model.paths[LIMIT] == 0
    assert model.paths[DIAG + "DeadlineSecond"] == 66
    assert model.paths[DIAG + "ConfirmedSecond"] == 64
    assert model.paths[DIAG + "FallbackState"] == "on-time"
    assert model.paths[LIMIT] == 11000
    assert model.pv["/Ac/MaxPower"] == 30000


def test_last_valid_request_wins_and_rises_observe_the_hold():
    model = PowerLimitModel(ceiling=10000)
    model.step()
    assert model.request(8000)
    assert model.request(7500)
    assert not model.request(False)
    model.step()
    assert model.paths[DIAG + "CommandWatts"] == 7500
    assert model.request(12000)
    for _ in range(30):
        model.step()
        assert model.paths[DIAG + "TargetWatts"] == model.paths[LIMIT] == 7500
    model.step()
    assert model.paths[DIAG + "CommandWatts"] == 10000
    model.step()
    assert model.paths[LIMIT] == 10000


@pytest.mark.parametrize("refuse", [False, True])
def test_a_retained_limit_requires_explicit_release_and_readback(refuse):
    model = PowerLimitModel(ceiling=11000, retained_limit=True)
    model.step()
    assert model.request(9000)
    for _ in range(57):
        model.step()
    model.step(refuse=refuse)
    assert model.second == 58
    assert model.paths[DIAG + "State"] == "fallback"
    assert model.paths[DIAG + "CommandWatts"] == 11000
    assert model.paths[LIMIT] == 9000
    model.step()
    if refuse:
        assert model.paths[LIMIT] == 9000
        model.step()
        model.step()
        assert model.paths[DIAG + "State"] == "unconfirmed"
        assert model.paths[DIAG + "FallbackState"] == "unknown"
        assert model.paths[LIMIT] is None
        assert not model.request(8000)
    else:
        assert model.paths[LIMIT] == 11000
        assert model.paths[DIAG + "State"] == "idle"


def test_outage_discards_queued_request_and_needs_a_fresh_one():
    model = PowerLimitModel()
    model.step()
    assert model.request(7000)
    model.step(online=False)
    assert model.paths[LIMIT] is model.paths[DIAG + "CommandWatts"] is model.pv is None
    assert not model.request(9000)
    model.step()
    assert model.paths[DIAG + "State"] == "idle"
    assert model.paths[LIMIT] == 30000
    assert model.paths[DIAG + "TargetWatts"] is None
    assert model.request(0)


def test_failed_confirmation_blocks_commands_even_after_reconnect():
    model = PowerLimitModel()
    model.step()
    assert model.request(9000)
    for state in ("tighten", "confirming", "confirming", "unconfirmed"):
        model.step(refuse=True)
        assert model.paths[DIAG + "State"] == state
        assert model.paths[DIAG + "ReadbackWatts"] == 30000
    assert model.paths[LIMIT] is None
    assert not model.request(9000)
    model.step(online=False)
    model.step()
    assert model.paths[DIAG + "State"] == "conflict"
    assert model.paths[LIMIT] is None
    assert not model.request(9000)


@pytest.mark.parametrize("heartbeat", [57, 58, 59, 60])
def test_heartbeat_before_or_during_release_keeps_latest_valid_request(heartbeat):
    model = PowerLimitModel(readback_delay=3, device_ttl=90, retained_limit=True)
    for second in range(heartbeat + 61):
        if second == 1:
            assert model.request(9000)
        if second == heartbeat:
            assert model.request(0)
        model.step()
        if second == min(heartbeat, 58):
            assert model.paths[DIAG + "CommandWatts"] == (
                0 if heartbeat <= 58 else 30000
            )
        if second == 64:
            assert model.paths[LIMIT] == 0
            assert model.paths[DIAG + "DeadlineSecond"] == heartbeat + 60
    assert model.paths[DIAG + "ConfirmedSecond"] == heartbeat + 60


def test_release_window_reserves_a_slot_even_with_two_held_increases():
    model = PowerLimitModel(readback_delay=3, device_ttl=90, retained_limit=True)
    calls = {1: 0, 9: 9000, 13: 15000}
    for second in range(74):
        if second in calls:
            assert model.request(calls[second])
        model.step()
        if second == 69:
            assert model.paths[DIAG + "CommandWatts"] is None
        if second == 70:
            assert model.paths[DIAG + "CommandWatts"] == 30000
    assert model.paths[DIAG + "ConfirmedSecond"] == 73
    assert model.paths[DIAG + "FallbackState"] == "on-time"


def test_full_length_lease_rejects_tighter_limit_until_feedback_is_ready():
    model = PowerLimitModel(readback_delay=3, device_ttl=60, retained_limit=True)
    for second in range(65):
        if second == 1:
            assert model.request(9000)
        if second == 59:
            assert not model.request(0)
        if second == 62:
            assert model.request(0)
        model.step()
    assert model.paths[DIAG + "DeadlineSecond"] == 122
    model.step()
    assert model.paths[LIMIT] == 0


def test_repeated_ceiling_after_release_clears_old_recovery_record():
    model = PowerLimitModel(readback_delay=3, retained_limit=True)
    for second in range(124):
        if second == 1:
            assert model.request(9000)
        if second in range(59, 122, 5):
            assert model.request(30000)
        model.step(online=second != 122)
    assert model.paths[DIAG + "State"] == "idle"
    assert model.request(9000)


@pytest.mark.parametrize("period", [1, 2])
def test_tiny_changes_are_grouped_without_exceeding_target(period):
    model = PowerLimitModel()
    baseline = PowerLimitModel(min_interval=1)
    model.step()
    baseline.step()
    for t in range(60):
        request = 9000 - t // period
        for run in (model, baseline):
            assert run.request(request)
            run.step()
            assert request - 60 <= run.paths[DIAG + "TargetWatts"] <= request
    assert model.paths[DIAG + "CommandCount"] == 13
    assert baseline.paths[DIAG + "CommandCount"] == (60 if period == 1 else 30)
    assert model.paths[DIAG + "DeadlineSecond"] == 120
    for request in (4000, 0):
        assert model.request(request)
        model.step()
        assert model.paths[DIAG + "CommandWatts"] == request


def test_steady_request_after_burst_recovers_after_the_rise_hold():
    model = PowerLimitModel()
    model.step()
    for request in (9000, 8999):
        assert model.request(request)
        model.step()
    assert model.paths[DIAG + "State"] == "coalesced"
    assert model.paths[DIAG + "TargetWatts"] == 8939
    for _ in range(30):
        assert model.request(8999)
        model.step()
        assert model.paths[LIMIT] == 8939
    model.step()
    assert model.paths[DIAG + "CommandWatts"] == 8999


@pytest.mark.parametrize(
    "args",
    [
        ["--request", "0", "1000"],
        ["--request", "1", "30001"],
        ["--request", "1", "9000", "--request", "1", "0"],
        ["--ceiling-watts", "-1"],
        ["--available-watts", "30001"],
        ["--bus", "system"],
        ["--modbus", "--host", "localhost"],
        ["--modbus", "--port", "502"],
    ],
)
def test_cli_rejects_invalid_schedules_and_bus_selection_before_dbus_import(args):
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(TOOLS / "simulate_dbus_power_limit.py"),
            *args,
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "error:" in result.stderr and not result.stdout


@pytest.mark.parametrize("fault", ["writer-lost", "writer-replaced", "foreign-sender"])
def test_separate_controller_writer_cannot_be_rebound(fault):
    from simulate_dbus_power_limit import _ControllerWriter
    from ess_ownership import Ownership

    guard = Ownership(30000, 3)
    guard.update(":owner")
    writer = _ControllerWriter(guard)

    def verified(owner, sender):
        return owner == ":owner" and sender in (":first", ":second")

    assert guard.authorize(writer.authorize_sender(":first", verified))
    if fault == "writer-lost":
        writer.changed(":first", ":first", "")
    else:
        sender = ":second" if fault == "writer-replaced" else ":stranger"
        assert not guard.authorize(writer.authorize_sender(sender, verified))
    assert guard.reason == fault
    assert not guard.authorize(writer.authorize_sender(":first", verified))
    assert guard.reason == fault


def test_unverified_writer_cannot_borrow_current_owner():
    from simulate_dbus_power_limit import _ControllerWriter
    from ess_ownership import Ownership

    guard = Ownership(30000, 3)
    writer = _ControllerWriter(guard)
    writer.changed("com.victronenergy.hub4", "", ":owner")
    assert not guard.authorize(writer.authorize_sender(":stranger", None))
    assert guard.reason == "foreign-sender"


def test_absent_owner_at_start_does_not_hide_a_later_invalid_readback():
    from ess_ownership import Ownership
    from simulate_dbus_power_limit import _ControllerWriter

    guard = Ownership(30000, 3)
    writer = _ControllerWriter(guard)
    guard.update(None)
    guard.observe(0, None)
    assert guard.state == "waiting-owner" and guard.blocked
    guard.update(":owner")
    writer.changed(":unrelated", ":unrelated", "")
    assert guard.authorize(":owner")
    guard.observe(1, True)
    guard.observe(2, 30000)
    assert guard.state == "invalid-limit" and not guard.authorize(":owner")
