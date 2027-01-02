"""Short, deterministic checks for the long-running offline monitor lab."""

import json
from pathlib import Path
import subprocess
import sys

import pytest


def run_lab(*args):
    return subprocess.run(
        [
            sys.executable,
            "-IB",
            str(Path(__file__).parent / "soak_monitoring.py"),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=20,
    )


def test_accelerated_outages_recover_without_leaking_workers_or_stale_power():
    result = run_lab("--seconds", "240", "--outages", "8")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["seconds"] == 240
    assert report["polls"] >= 80
    assert report["failures"] == report["recoveries"] == report["outages"] == 8
    assert report["peak_in_flight"] == 1
    assert report["deadline_checks"] == report["late_replies"] == 2
    assert report["offline_retries"] == 2
    assert report["fd_peak_delta"] == report["fd_delta"] == 0
    assert report["session_peak"] == 1
    assert report["session_final"] == 0
    assert report["max_recovery_s"] == 20
    assert report["clock"] == "virtual"
    assert report["cpu_s"] >= 0
    assert report["block_growth"] <= 4096
    assert report["resources"][-1]["peak_rss_mib"] > 0
    assert report["result"] == "pass"


@pytest.mark.parametrize(
    "args",
    [
        ("--seconds", "0"),
        ("--outages", "-1"),
        ("--seconds", "20", "--outages", "2"),
        ("--host", "inverter.invalid"),
    ],
)
def test_invalid_or_network_options_are_rejected(args):
    result = run_lab(*args)
    assert result.returncode == 2 and "usage:" in result.stderr


def test_no_faults_give_regular_polls():
    result = run_lab("--seconds", "100", "--outages", "0")
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["polls"] == 50
    assert data["failures"] == data["recoveries"] == 0
    assert data["p99_cycle_ms"] >= 0
