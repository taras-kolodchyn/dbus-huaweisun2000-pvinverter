"""Run the standalone loopback suites under pytest as well as in the Venus lab."""

import json

import pytest

from integration.check_smart_dongle import DongleTest
from integration.check_dongle_evidence import EvidenceTests
from offline_cli import run_tool

# Re-export both unittest suites for pytest discovery.
__all__ = ["DongleTest", "EvidenceTests"]


@pytest.mark.parametrize("case", ["external-cut", "refused", "lost-ack-outage"])
def test_dongle_fault_cli_reconciles_counts_with_trace(case):
    rows = json.loads(
        run_tool(
            "simulate_dongle_faults.py", "--scenario", case, "--compare", "--trace"
        )
    )
    assert {(r["guarded"], r["gradient"]) for r in rows} == {
        (g, s) for g in (True, False) for s in (0.5, 5)
    }
    for row in rows:
        trace = row["trace"]
        assert row["attempts"] == sum(t["command_w"] is not None for t in trace)
        assert row["offline_s"] == sum(t["result"] == "offline" for t in trace)
        if case == "refused":
            assert row["accepted"] < row["attempts"]
        if case == "lost-ack-outage":
            assert row["offline_s"] == 5


def test_timer_matrix_does_not_confuse_device_release_with_observation():
    rows = json.loads(run_tool("simulate_dongle_timers.py", "--device-ttl", "90"))
    assert len(rows) == 24
    for row in rows:
        assert row["writes"] == 1 and row["ttl_s"] == 90
        if row["case"] == "ethernet-loss" and row["mode"] == "write":
            assert row["expires_s"] == 90 < row["observed_s"] == row["reconnect_s"]
        if row["mode"] == "retain":
            assert row["expires_s"] is None and row["observed_s"] is None


def test_priority_reduces_queue_time_without_losing_confirmation():
    report = json.loads(run_tool("simulate_dongle_latency.py", "--compare", 3))
    fifo, priority = report["fifo"], report["priority"]
    assert fifo["states"] == priority["states"] == {"confirmed": 3}
    assert priority["missed_3s"] < fifo["missed_3s"]
    assert priority["queue_ms"]["p95"] < fifo["queue_ms"]["p95"]


def test_late_response_is_not_a_second_write():
    result = json.loads(run_tool("simulate_dongle_latency.py", "--trace"))
    assert result["late_replies"] == result["timeouts"] == result["reconnects"] == 1
    assert result["writes"] == [0]
    assert (
        result["accepted_ms"]
        < result["ack_ms"]
        < result["confirmed_ms"]
        < result["zero_ms"]
    )


def test_staircase_coalescing_preserves_last_request():
    results = json.loads(run_tool("compare_ess_polling.py", "--staircase"))
    assert len(results) == 4
    for row in results:
        assert row["confirmed"] == len(row["commands"]) == (2 if row["group_ms"] else 4)
        assert row["readback_8s_w"] == row["commands"][-1][1] == 8850
