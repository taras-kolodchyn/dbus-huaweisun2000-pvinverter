import csv
import io
from pathlib import Path
import sys

import pytest

from offline_cli import compare_isolated, run_tool

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from simulate_venus_ess import (  # noqa: E402
    Plan,
    Recovery,
    Supervisor,
    VenusPlanner,
    simulate,
)


@pytest.mark.parametrize(
    "options, reason",
    [
        ({"readback_delay": 0}, "readback or response delay"),
        ({"response_delay": 61}, "readback or response delay"),
        ({"ack_delay": -0.1}, "acknowledgement delay"),
        ({"scenario": "conflict", "ceiling_watts": 9000}, "distinct lower ESS limit"),
    ],
)
def test_invalid_scenario_rejected_before_first_sample(options, reason):
    with pytest.raises(ValueError, match=reason):
        next(simulate(**options))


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
    assert all(r.readback_watts == 9000 for r in rows[1:78])
    assert rows[77].state == "fallback"
    assert rows[77].command_watts == 11000
    assert rows[78].confirmed_second == 78
    assert rows[80].deadline_second == 80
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


@pytest.mark.parametrize(
    "scenario,first_poll", [("disconnect", 36), ("reboot", 36), ("hang", 24)]
)
def test_independent_recovery_releases_sticky_limit_once_after_two_observations(
    scenario, first_poll
):
    rows = run_scenario(
        "--scenario", scenario, "--retained-limit", "--ceiling-watts", "11000"
    )
    assert all(not r["command_watts"] for r in rows[21 : first_poll + 1])
    assert rows[first_poll]["readback_watts"] == "9000"
    assert rows[first_poll + 1]["state"] == "restore"
    assert rows[first_poll + 1]["command_watts"] == "11000"
    assert rows[first_poll + 3]["state"] == "restored"
    assert all(not r["command_watts"] for r in rows[first_poll + 2 : 40])
    assert rows[40]["command_watts"] == "9000"


def test_external_cap_during_outage_is_never_overwritten():
    rows = run_scenario("--scenario", "conflict", "--retained-limit")
    assert rows[36]["readback_watts"] == "6500"
    assert rows[40]["state"] == "conflict"
    assert all(not r["command_watts"] for r in rows[21:])


def test_conflict_scenario_respects_small_ratings_and_nondefault_ceiling():
    rows = list(
        simulate(
            scenario="conflict",
            max_watts=5000,
            ceiling_watts=4000,
            available_watts=3500,
            loads=(900, 1100, 1200),
        )
    )
    assert 0 <= rows[36].readback_watts < 2700
    assert rows[36].state == "conflict"
    assert all(not r.command_watts for r in rows[21:])


def test_timeout_prevents_silent_retries_if_confirmation_arrives_too_late():
    rows = run_scenario("--readback-delay", "4", "--confirmation-seconds", "3")
    assert rows[3]["state"] == "unconfirmed"
    assert rows[4]["readback_watts"] == "9000"
    assert all(not r["command_watts"] for r in rows[1:])


def test_late_disconnect_without_margin_needs_a_verified_release():
    rows = run_scenario(
        "--scenario", "late-disconnect", "--retained-limit", "--release-margin", "0"
    )
    assert rows[80]["model_limit_watts"] == "9000"
    assert rows[82]["command_watts"] == "30000"
    assert rows[84]["state"] == "restored"
    assert rows[84]["fallback_state"] == "late"


def test_restart_during_release_cannot_replay_or_confirm_stale_data():
    record = Recovery.checkpoint("inverter", 11000, 0, 10)
    recovery = Recovery(record, "inverter", 11000)
    assert recovery.tick(21, 0).command_watts is None
    assert recovery.tick(22, 0).command_watts == 11000
    restarted = Recovery(recovery.record, "inverter", 11000)
    assert restarted.tick(23, 0).command_watts is None
    assert restarted.tick(24, 11000).state == "restoring"
    assert restarted.tick(25, None).state == "offline"
    assert restarted.tick(26, 11000).state == "restoring"
    assert restarted.tick(27, 11000).state == "restored"
    assert restarted.record is None


def test_cached_original_before_delayed_apply_cannot_clear_recovery_record():
    recovery = Recovery(Recovery.checkpoint("pv", 30000, 9000, 10), "pv", 30000)
    assert recovery.tick(11, 30000).state == "checking"
    assert recovery.tick(12, 30000).state == "checking"
    assert recovery.tick(13, 9000).command_watts is None
    assert recovery.tick(14, 9000).command_watts == 30000


def test_unconfirmed_change_never_rearms_after_a_simulated_reboot():
    rows = run_scenario(
        "--scenario", "reboot", "--readback-delay", "6", "--retained-limit"
    )
    assert rows[3]["state"] == "unconfirmed"
    assert rows[36]["readback_watts"] == "9000"
    assert all(not row["command_watts"] for row in rows[4:])
    assert rows[40]["state"] == "conflict"


def test_unverified_release_times_out_without_retrying():
    recovery = Recovery(Recovery.checkpoint("pv", 30000, 0, 20), "pv", 30000)
    recovery.tick(22, 0)
    assert recovery.tick(23, 0).command_watts == 30000
    assert recovery.tick(28, 0) == Plan(None, None, "restore-unverified")
    assert recovery.record


def test_missing_or_untrusted_recovery_records_block_any_release():
    for record in (
        None,
        "invalid",
        "{}",
        Recovery.checkpoint("other", 30000, 9000, 90),
        Recovery.checkpoint("pv", 12000, 9000, 90),
        Recovery.checkpoint("pv", 30000, 9000, 10),
        Recovery.checkpoint("pv", 30000, 9000, 110),
    ):
        recovery = Recovery(record, "pv", 30000)
        assert recovery.tick(100, 9000) == Plan(None, None, "conflict")
        assert recovery.tick(101, 9000) == Plan(None, None, "conflict")


def test_unconfirmed_command_stops_even_repeated_requests():
    rows = list(simulate(scenario="refusal"))
    assert rows[0].command_watts == 9000
    assert rows[1].state == rows[2].state == "confirming"
    assert all(r.command_watts is None for r in rows[1:])
    assert all(r.state == "unconfirmed" for r in rows[3:])
    assert rows[20].request_watts == 9000
    assert rows[20].readback_watts == 30000


def test_old_readback_can_arrive_before_confirmation_without_a_second_command():
    planner = VenusPlanner(30000, 30000)
    planner.tick(0, 30000)
    assert planner.request(9000)
    assert planner.tick(0, 30000).command_watts == 9000
    assert planner.tick(1, 30000) == Plan(9000, None, "confirming")
    assert planner.request(8000)
    assert planner.tick(2, 30000) == Plan(8000, None, "confirming")
    assert planner.tick(3, 9000) == Plan(8000, 8000, "steady")
    assert planner.tick(4, 6500).state == "unconfirmed"
    assert not planner.request(9000)


def run_scenario(*args):
    result = compare_isolated("simulate_venus_ess.py", *args)
    assert result.returncode == 0, result.stderr
    return list(csv.DictReader(io.StringIO(result.stdout)))


def test_delays_affect_independent_signals_without_restarting_the_ramp_on_renewal():
    rows = run_scenario("--readback-delay", "2", "--response-delay", "1.5")
    assert rows[1]["readback_watts"] == "30000"
    assert float(rows[1]["model_power_watts"]) == 12000
    assert rows[2]["readback_watts"] == "9000"
    assert float(rows[2]["model_power_watts"]) == 11925
    assert rows[5]["command_watts"] == "9000"
    assert float(rows[6]["model_power_watts"]) == 11325
    assert float(rows[22]["model_power_watts"]) == 9000


def test_delayed_ack_precedes_readback_and_cannot_confirm_a_limit():
    rows = run_scenario("--ack-delay", "0.4", "--readback-delay", "3")
    assert rows[1]["ack_elapsed_s"] == "0.4"
    assert rows[1]["readback_watts"] == "30000"
    assert rows[2]["state"] == "confirming"
    assert rows[3]["readback_watts"] == "9000"
    assert all(not r["command_watts"] for r in rows[1:5])


def test_lost_ack_does_not_duplicate_a_command_confirmed_by_readback():
    rows = run_scenario("--scenario", "lost-ack", "--readback-delay", "2")
    assert all(not r["ack_elapsed_s"] for r in rows[:5])
    assert all(not r["command_watts"] for r in rows[1:5])
    assert rows[2]["state"] == "steady"
    assert rows[2]["readback_watts"] == "9000"


def test_disconnect_one_second_before_ess_timeout_never_extends_device_lease():
    rows = list(
        simulate(scenario="late-disconnect", ceiling_watts=10500, release_margin=0)
    )
    assert rows[79].state == rows[80].state == "offline"
    assert rows[79].model_limit_watts == 9000
    assert rows[80].model_limit_watts == rows[81].readback_watts == 10500
    assert rows[81].state == "checking"
    assert rows[82].state == "restored"
    assert rows[83].state == "idle"


def test_heartbeat_off_the_refresh_schedule_aligns_last_renewal_to_ess_deadline():
    planner = VenusPlanner(30000, 30000, release_margin=0)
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
    planner = VenusPlanner(30000, 30000, release_margin=0)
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
    for second in range(1, 57):
        assert not planner.request(False)
        assert planner.tick(second, 5400).target_watts == 5400
    assert planner.tick(57, 5400) == Plan(30000, 30000, "fallback")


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
    rows = run_scenario("--gradient", "5", "--loads", "4000", "5000", "3000")
    assert rows[0]["command_watts"] == "9000"
    assert rows[1]["command_watts"] == ""
    assert float(rows[2]["grid_l3_watts"]) == 0


@pytest.mark.parametrize("ttl", [10, 30, 60, 90, 120])
@pytest.mark.parametrize("sticky", [True, False])
def test_device_timer_does_not_extend_ess_or_invalidate_its_own_recovery(ttl, sticky):
    options = dict(
        device_ttl=ttl, retained_limit=sticky, ceiling_watts=11000, release_margin=0
    )
    online = list(simulate(**options))
    assert all(r.model_limit_watts == 9000 for r in online[1:80])
    assert online[80].state == "fallback"
    assert online[81].model_limit_watts == 11000
    assert not any(r.command_watts == 9000 for r in online[80:])
    rows = list(simulate(scenario="late-disconnect", **options))
    assert rows[80].state == "offline"
    assert rows[81].state == "checking"
    assert not any(r.state == "conflict" for r in rows)
    assert any(r.state == "restored" for r in rows[82:])
    releases = [r.second for r in rows if r.command_watts == 11000]
    assert releases == ([82] if sticky or ttl > 60 else [])
    assert rows[-1].model_limit_watts == 11000


@pytest.mark.parametrize("ttl", [0, 1, 20, 91, 121, 10.0, True, None])
def test_device_ttl_must_be_one_of_the_supported_integer_values(ttl):
    with pytest.raises(ValueError):
        next(simulate(device_ttl=ttl))


def test_cli_long_timer_and_independent_ess_deadline():
    rows = run_scenario("--device-ttl", "90", "--scenario", "late-disconnect")
    assert rows[77]["command_watts"] == "30000"
    assert rows[78]["confirmed_second"] == "78"
    assert rows[80]["fallback_state"] == "on-time"
    assert rows[81]["model_limit_watts"] == "30000"
    assert all(not r["command_watts"] for r in rows[78:])


@pytest.mark.parametrize("ttl", [90, 120])
def test_long_device_timer_does_not_freeze_raising_or_renew_after_silence(ttl):
    planner = VenusPlanner(30000, 30000, device_ttl=ttl)
    planner.tick(0, 30000)
    readback = 30000
    for second in range(198):
        if second <= 140 and second % 5 == 0:
            assert planner.request(9000 if second < 5 else 11000)
        plan = planner.tick(second, readback)
        if plan.command_watts is not None:
            assert second <= 140 or second == 197
            readback = plan.command_watts
        if 35 <= second < 197:
            assert readback == 11000
            assert second - planner.last_command[0] < ttl
    assert plan == Plan(30000, 30000, "fallback")


def test_heartbeat_just_before_half_ttl_and_late_outage():
    owner = Supervisor("pv", 30000, 30000, 3, 90, release_margin=0)
    for second in range(103):
        plan = owner.tick(
            second, 9000 if second in (0, 44) else None, 30000 if second == 0 else 9000
        )
        if second == 44:
            assert plan.command_watts == 9000
    owner.tick(103, None, None, "offline")
    owner.tick(104, None, None, "offline")
    assert owner.tick(105, None, 9000).state == "checking"
    assert owner.tick(106, None, 9000).command_watts == 30000


def test_fallback_intent_prevents_duplicate_after_restart_with_stale_feedback():
    owner = Supervisor("pv", 30000, 30000, 3, 90, release_margin=0)
    for second in range(81):
        plan = owner.tick(
            second, 9000 if second in (0, 20) else None, 30000 if second == 0 else 9000
        )
    assert plan.command_watts == 30000
    owner.tick(81, None, None, "reboot")
    for second in range(82, 86):
        assert owner.tick(second, None, 9000).command_watts is None
    assert owner.tick(86, None, 30000).state == "restoring"
    assert owner.tick(87, None, 30000).state == "restored"


def test_no_adoption_of_unowned_limit_even_if_equal_to_request():
    for request in [6500, 9000, 30000]:
        owner = Supervisor("pv", 30000, 30000, 3)
        assert owner.tick(0, request, 6500) == Plan(None, None, "conflict")
        assert owner.tick(1, request, 30000).command_watts is None


def test_returning_hung_planner_cannot_race_watchdog_even_after_second_failure():
    owner = Supervisor("pv", 30000, 30000, 3)
    for offset in (0, 10):
        assert owner.tick(offset, 9000, 30000).command_watts == 9000
        for n in (1, 2, 3):
            assert owner.tick(offset + n, None, 9000, "hang").state == "hang"
        assert owner.tick(offset + 4, 7000, 9000).state == "checking"
        assert owner.tick(offset + 5, None, 9000).command_watts == 30000
        owner.tick(offset + 6, None, 30000)
        assert owner.tick(offset + 7, None, 30000).state == "restored"
        owner.tick(offset + 8, None, 30000)
        owner.tick(offset + 9, None, 30000)


def test_delayed_confirmation_cannot_create_a_late_sixty_second_lease():
    planner = VenusPlanner(30000, 30000, device_ttl=60, release_margin=0)
    planner.tick(0, 30000)
    for second in range(62):
        if second in (0, 1):
            assert planner.request(9000)
        # The first command takes two seconds to confirm. The second request
        # has extended ESS by one second when the original cap expires.
        readback = 9000 if 2 <= second < 60 else 30000
        proposed = planner.tick(second, readback)
        assert proposed.command_watts == (9000 if second == 0 else None)
    assert proposed == Plan(30000, None, "fallback")


@pytest.mark.parametrize("ttl", [10, 30, 60, 90, 120])
@pytest.mark.parametrize("retained", [False, True])
@pytest.mark.parametrize("delay", [1, 2, 3])
def test_release_reserves_confirmation_time_for_all_timers(ttl, retained, delay):
    rows = list(
        simulate(
            device_ttl=ttl,
            retained_limit=retained,
            readback_delay=delay,
            ceiling_watts=11000,
        )
    )
    assert rows[77].command_watts == 11000
    assert rows[77].deadline_second == 80
    assert rows[77].fallback_state == "pending"
    assert rows[77].readback_watts == 9000
    assert rows[77 + delay].readback_watts == 11000
    assert rows[-1].confirmed_second == 77 + delay
    assert rows[-1].fallback_state == "on-time"
    assert all(r.command_watts is None for r in rows[78:])


def test_late_unknown_and_unconfirmed_are_distinct_from_on_time():
    rows = list(simulate(device_ttl=90, release_margin=0, readback_delay=2))
    assert rows[80].fallback_state == "overdue"
    assert rows[82].fallback_state == "late"
    assert rows[82].confirmed_second == 82
    rows = list(simulate(device_ttl=90, scenario="late-disconnect", readback_delay=3))
    assert rows[80].fallback_state == "unknown"
    assert rows[81].confirmed_second is None
    assert rows[82].confirmed_second == 82
    assert rows[82].fallback_state == "late"
    assert [r.command_watts for r in rows[77:] if r.command_watts is not None] == [
        30000
    ]


@pytest.mark.parametrize(
    "option",
    [
        {"confirmation_seconds": True},
        {"confirmation_seconds": 0},
        {"confirmation_seconds": 6},
        {"recovery_gradient": 0},
        {"recovery_gradient": 101},
        {"min_interval": False},
        {"min_interval": 0},
        {"min_interval": 6},
        {"release_margin": True},
        {"release_margin": -1},
        {"release_margin": 6},
    ],
)
def test_invalid_policy_options_are_rejected(option):
    with pytest.raises(ValueError):
        next(simulate(**option))


@pytest.mark.parametrize(
    "flags", [("--leg", "A"), ("--recovery-gradient", 5), ("--nominal-bound", "late")]
)
def test_unpaired_trial_overrides_cannot_produce_a_trajectory(flags):
    assert not run_tool("simulate_venus_ess.py", *flags, expected=2)
