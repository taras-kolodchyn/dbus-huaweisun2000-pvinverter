import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from ess_watchdog import Recovery, Watchdog, TRIAL_ORIGINAL  # noqa: E402
from simulate_timer_trial import simulate  # noqa: E402


def test_missing_heartbeat_latches_even_if_driver_returns():
    watch = Watchdog()
    for second in range(5):
        assert not watch.tick(second, heartbeat=True)
    for second in range(5, 8):
        assert not watch.tick(second, heartbeat=False)
    assert watch.tick(8, heartbeat=True)
    assert watch.tick(9, heartbeat=True)


@pytest.mark.parametrize("timer", [10, 30, 60, 90, 120])
@pytest.mark.parametrize("sticky", [False, True])
def test_isolated_trial_distinguishes_timer_from_release(timer, sticky):
    result = simulate(device_ttl=timer, retained_limit=sticky)
    assert result["restored"] and result["final"] == TRIAL_ORIGINAL
    assert result["device_release_s"] == (None if sticky else timer)
    assert result["recovery_start_s"] == max(120, timer + 30)
    assert [r["address"] for r in result["actions"]] == (
        [40126, 42019, 42014] if sticky else [42019, 42014]
    )


@pytest.mark.parametrize("scenario,start", [("hang", 24), ("reboot", 36)])
def test_takeover_restores_registers_in_order_without_driver(scenario, start):
    result = simulate(scenario=scenario, retained_limit=True)
    assert result["restored"] and result["final"] == TRIAL_ORIGINAL
    assert result["recovery_start_s"] == start
    assert [(r["second"], r["address"], r["value"]) for r in result["actions"]] == [
        (start + 1, 40126, 30000),
        (start + 3, 42019, 0),
        (start + 5, 42014, 0),
    ]
    assert result["verified_s"] == start + 7


def test_restart_after_release_does_not_replay():
    info = simulate(scenario="restart", retained_limit=True)
    assert info["restored"]
    assert [a["address"] for a in info["actions"]] == [40126, 42019, 42014]
    assert info["restarts"] == 1


def test_foreign_value_during_reboot_is_preserved():
    info = simulate(scenario="conflict", retained_limit=True)
    assert not info["restored"] and info["state"] == "conflict"
    assert info["actions"] == [] and info["final"]["40126"] == 6500


def trial_record():
    return Recovery.checkpoint("pv", 30000, 5400, 0, 90, trial=True)


def recover(record):
    return Recovery(record, "pv", 30000, device_ttl=90, trial=True)


LIVE = {**TRIAL_ORIGINAL, "40126": 5400, "42014": 1, "42019": 90}


@pytest.mark.parametrize(
    "key,value",
    [
        ("40125", 900),
        ("40126", 4700),
        ("42014", 0),
        ("42017", 5000),
        ("42019", 0),
        ("42019", 30),
        ("42014", True),
    ],
)
def test_foreign_change_in_any_register_latches_even_across_restart(key, value):
    watch = recover(trial_record())
    assert watch.tick(44, LIVE).state == "checking"
    assert watch.tick(45, {**LIVE, key: value}).state == "conflict"
    assert watch.action is None
    restarted = recover(watch.record)
    assert restarted.tick(46, LIVE).state == "conflict"


@pytest.mark.parametrize(
    "key,value",
    [
        ("sent", -1),
        ("sent", 40),
        ("ttl", 30),
        ("original", {}),
        ("limit", 30000),
        ("released", {"42017": 23}),
        ("released", {"40126": 26}),
    ],
)
def test_invalid_intent_blocks_release(key, value):
    record = json.loads(trial_record())
    record[key] = value
    assert recover(json.dumps(record)).tick(24, LIVE).state == "conflict"


def test_lost_release_and_reboot_cannot_clear_timer_or_blindly_retry():
    watch = recover(trial_record())
    watch.tick(24, LIVE)
    assert watch.tick(25, LIVE).command_watts == 30000
    restarted = recover(watch.record)
    for second in range(26, 35):
        plan = restarted.tick(second, LIVE)
        assert restarted.action is None
    assert plan.state == "restore-unverified"
    assert restarted.tick(200, LIVE).state == "conflict"


def test_cli_restarts_from_journal_without_site_packages():
    command = [
        sys.executable,
        "-I",
        "-S",
        str(TOOLS / "simulate_timer_trial.py"),
        "--device-ttl",
        "90",
        "--scenario",
        "reboot",
        "--retained-limit",
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["restored"]
