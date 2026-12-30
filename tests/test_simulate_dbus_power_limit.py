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
        if second == 65:
            assert not model.request(bad)
        model.step()
        if 1 < second < 66:
            assert model.paths[LIMIT] == 0
    assert model.paths[DIAG + "State"] == "fallback"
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
    for _ in range(60):
        model.step()
    model.step(refuse=refuse)
    assert model.second == 61
    assert model.paths[DIAG + "State"] == "fallback"
    assert model.paths[DIAG + "CommandWatts"] == 11000
    assert model.paths[LIMIT] == 9000
    model.step()
    if refuse:
        assert model.paths[LIMIT] == 9000
        model.step()
        model.step()
        assert model.paths[DIAG + "State"] == "unconfirmed"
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


@pytest.mark.parametrize(
    "args",
    [
        ["--request", "0", "1000"],
        ["--request", "1", "30001"],
        ["--request", "1", "9000", "--request", "1", "0"],
        ["--ceiling-watts", "-1"],
        ["--available-watts", "30001"],
        ["--bus", "system"],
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
