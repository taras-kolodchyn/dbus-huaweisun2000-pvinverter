import csv
import io
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from simulate_venus_ess import Plan, VenusPlanner, simulate  # noqa: E402


def test_least_loaded_phase_vs_total_at_full_battery():
    total = list(simulate(regulation="total"))[20]
    per_phase = list(simulate())[20]
    assert total.request_watts == 12000
    assert total[-3:] == (-1000, 0, 1000)
    assert per_phase.request_watts == 9000
    assert per_phase[-3:] == (0, 1000, 2000)
    assert next(simulate(loads=(15000, 16000, 17000))).request_watts == 30000


@pytest.mark.parametrize("gradient,seconds", [(0.5, 20), (5, 2)])
def test_readback_is_neither_a_request_echo_nor_measured_power(gradient, seconds):
    rows = list(simulate(gradient=gradient))
    assert rows[0].command_watts == 9000
    assert rows[0].readback_watts == 30000
    assert rows[1].readback_watts == 9000
    assert rows[1].model_power_watts == 12000 - 30000 * gradient / 100
    assert rows[seconds - 1].model_power_watts > 9000
    assert rows[seconds].model_power_watts == 9000
    assert rows[seconds].grid_l1_watts == 0


def test_renewals_do_not_keep_ess_alive_and_release_respects_external_limit():
    rows = list(simulate(ceiling_watts=11000))
    assert [r.second for r in rows if r.request_watts] == [0, 5, 10, 15, 20]
    assert [r.second for r in rows if r.command_watts == 9000] == list(range(0, 71, 5))
    assert all(r.readback_watts == 9000 for r in rows[1:80])
    assert rows[80].state == "fallback"
    assert rows[80].command_watts is None
    assert rows[80].readback_watts == rows[81].readback_watts == 11000
    assert rows[81].command_watts is None


def test_zero_is_a_real_limit_and_a_lower_external_cap_needs_no_command():
    rows = list(simulate(loads=(3000, 0, 5000), gradient=5))
    assert rows[0].command_watts == rows[5].command_watts == 0
    assert rows[8].model_power_watts == 0
    capped = list(simulate(ceiling_watts=7000))
    assert all(r.command_watts is None and r.readback_watts == 7000 for r in capped)


def test_missing_link_expires_device_limit_and_discards_old_requests():
    rows = list(simulate(scenario="disconnect"))
    assert rows[20].command_watts == 9000
    assert rows[25].request_watts == 9000
    assert all(r.readback_watts is None for r in rows[21:36])
    assert rows[29].model_limit_watts == 9000
    assert rows[30].model_limit_watts == 30000
    assert rows[31].grid_l1_watts < 0
    assert rows[36].readback_watts == 30000
    assert all(r.command_watts is None and r.target_watts is None for r in rows[21:40])
    assert rows[40].command_watts == 9000


def test_unconfirmed_command_stops_even_repeated_requests():
    rows = list(simulate(scenario="refusal"))
    assert rows[0].command_watts == 9000
    assert all(r.state == "unconfirmed" and r.command_watts is None for r in rows[1:])
    assert rows[20].request_watts == 9000
    assert rows[20].readback_watts == 30000


def test_disconnect_one_second_before_ess_timeout_never_extends_device_lease():
    rows = list(simulate(scenario="late-disconnect", ceiling_watts=10500))
    assert rows[79].state == rows[80].state == "offline"
    assert rows[79].model_limit_watts == 9000
    assert rows[80].model_limit_watts == rows[81].readback_watts == 10500
    assert rows[81].state == "idle"


def test_heartbeat_off_the_refresh_schedule_aligns_last_renewal_to_ess_deadline():
    planner = VenusPlanner(30000, 30000)
    planner.tick(0, 30000)
    assert planner.request(1000)
    assert planner.tick(0, 30000).command_watts == 1000
    for second in range(1, 63):
        if second == 3:
            assert planner.request(1000)
        plan = planner.tick(second, 1000)
        if second == 53:
            assert plan.command_watts == 1000
        if second > 53:
            assert plan.command_watts is None
    assert planner.tick(63, 30000) == Plan(30000, None, "fallback")


def test_queued_rise_one_second_before_expiry_cannot_start_a_new_device_lease():
    planner = VenusPlanner(30000, 30000)
    planner.tick(0, 30000)
    readback = 30000
    for second in range(62):
        if second < 3:
            assert planner.request(1000 * (second + 1))
        plan = planner.tick(second, readback)
        if plan.command_watts is not None:
            assert second <= 52
            readback = plan.command_watts
    assert plan == Plan(2000, None, "hold")
    assert planner.tick(62, 30000) == Plan(30000, None, "fallback")


def test_request_requires_feedback_and_invalid_values_do_not_renew_it():
    planner = VenusPlanner(30000, 30000)
    assert not planner.request(12000)
    assert planner.tick(0, 30000).state == "idle"
    assert planner.request(5400.9)
    for bad in (-1, 30001, True, "2400", None, float("nan"), float("inf")):
        assert not planner.request(bad)
    assert planner.tick(0, 30000) == Plan(5400, 5400, "tighten")
    for second in range(1, 60):
        assert not planner.request(False)
        assert planner.tick(second, 5400).target_watts == 5400
    assert planner.tick(60, 5400) == Plan(30000, 30000, "fallback")


def test_pending_rise_does_not_bypass_hold_and_is_cancelled_by_feedback_loss():
    planner = VenusPlanner(30000, 30000)
    planner.tick(0, 30000)
    assert planner.request(5000)
    assert planner.tick(0, 30000).command_watts == 5000
    assert planner.request(8000)
    assert planner.tick(1, 5000) == Plan(5000, None, "hold")
    assert planner.request(2000)
    assert planner.tick(2, None).state == "offline"
    assert not planner.request(3000)
    assert planner.tick(3, 5000) == Plan(None, None, "idle")
    assert planner.tick(31, 30000) == Plan(None, None, "idle")


@pytest.mark.parametrize(
    "options",
    [
        {"loads": (1, 2)},
        {"loads": (1000, -100, 5)},
        {"max_watts": 0},
        {"available_watts": 30001},
        {"ceiling_watts": -1},
        {"gradient": float("nan")},
        {"scenario": "hardware"},
        {"regulation": "unknown"},
    ],
)
def test_invalid_scenarios(options):
    with pytest.raises(ValueError):
        next(simulate(**options))


def test_cli_without_dbus_or_modbus():
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(TOOLS / "simulate_venus_ess.py"),
            "--gradient",
            "5",
            "--loads",
            "4000",
            "5000",
            "3000",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert rows[0]["command_watts"] == "9000"
    assert rows[1]["command_watts"] == ""
    assert float(rows[2]["grid_l3_watts"]) == 0
