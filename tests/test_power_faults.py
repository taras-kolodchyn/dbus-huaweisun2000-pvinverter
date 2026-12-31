from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from simulate_power_faults import link_fault, site_fault, sweep  # noqa: E402


def test_power_loss_removes_both_planner_and_watchdog():
    results = sweep()
    assert sum(r["cases"] for r in results) == 600
    for r in results:
        expected = 3 if r["retained"] or r["timer_s"] > 60 else 60
        assert r["returned_by_60s"] == expected
    row = link_fault("cerbo-power-loss", 90)
    assert row["commands"] == [(0, 9000)]
    assert row["model_return_s"] == 90 and row["first_observed_return_s"] is None
    retained = link_fault("cerbo-power-loss", 10, True)
    assert retained["model_return_s"] is None and retained["final_limit_w"] == 9000


@pytest.mark.parametrize("kind", ["ethernet-loss", "inverter-reboot"])
@pytest.mark.parametrize("retained", [True, False])
def test_no_commands_without_feedback_or_reapplication_after_recovery(kind, retained):
    r = link_fault(kind, 90, retained)
    assert all(
        t <= 20 or (t >= r["reconnected_s"] and value == 30000)
        for t, value in r["commands"]
    )
    assert r["final_limit_w"] == 30000
    assert r["first_observed_return_s"] >= r["reconnected_s"]
    if kind == "ethernet-loss":
        assert not r["returned_by_60s"]
    else:
        assert r["returned_by_60s"]


def test_loss_of_bms_is_distinct_from_a_zero_charge_limit():
    missing = site_fault("bms-loss")
    assert missing["limit_w"] is None and missing["state"] == "gx-unavailable"
    blocked = site_fault("charge-stop")
    assert blocked["charge_budget_w"] == 0 and blocked["limit_w"] == 3000
    assert blocked["peak_unabsorbed_w"] == 11000


def test_pump_and_generator_transfer():
    slow = site_fault("heat-pump-stop")
    fast = site_fault("heat-pump-stop", 5)
    assert slow["before_limit_w"] == 14000 and slow["limit_w"] == 8000
    assert slow["peak_unabsorbed_w"] == 6000
    assert slow["unabsorbed_s"] == 42 and fast["unabsorbed_s"] == 6
    assert slow["unabsorbed_wh"] > fast["unabsorbed_wh"] > 0
    transfer = site_fault("generator")
    assert transfer["limit_w"] == 0 and transfer["backfeed_w"] == 11000
