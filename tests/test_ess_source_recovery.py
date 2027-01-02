"""Virtual clocks, journal ownership and source transfers with no device I/O."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ess_source_recovery import SourceRecovery  # noqa: E402
from ess_watchdog import Recovery  # noqa: E402
from simulate_ac_emergency import (  # noqa: E402
    DEVICE_TIMERS,
    Emergency,
    RATING,
    simulate,
    sweep,
)


def run(**kwargs):
    return simulate(Emergency(policy="source", gradient=5, **kwargs))


@pytest.mark.parametrize("fault", ["cerbo", "dongle", "cerbo-bms"])
@pytest.mark.parametrize(
    "source,cap", [("grid", 3000), ("island", 3000), ("generator", 0)]
)
def test_reconnect_after_load_rejection_does_not_pulse_to_ceiling(fault, source, cap):
    c = Emergency(source=source, fault=fault, fault_at=16, restore_s=25, gradient=5)
    assert (26, RATING, "restore") in simulate(c)["commands"]
    r = simulate(replace(c, policy="source"), trace=True)
    ticks = {row["t"]: row for row in r["trace"] if row["t"] % 1 == 0}
    for t in range(16, 25):
        assert ticks[t]["command_w"] is ticks[t]["observed_limit_w"] is None
    assert ticks[25]["planner"] == "checking"
    assert ticks[25]["command_w"] is None
    assert ticks[26]["command_w"] == cap
    assert all(row["device_limit_w"] == cap for row in r["trace"] if row["t"] >= 16)
    assert r["surplus_onset_after_balance_s"] is None
    assert r["first_release_observed_s"] is None


@pytest.mark.parametrize("fault", ["meter", "meter-stale", "bms"])
def test_confirmed_grid_keeps_original_ess_release_deadline(fault):
    r = run(source="grid", fault=fault, fault_at=16)
    assert r["commands"] == [(1, 3000, "tighten"), (72, RATING, "fallback")]
    assert r["first_release_observed_s"] == 73


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
@pytest.mark.parametrize("start", [0, 2, 5])
def test_generator_cuts_on_transfer_and_renews_even_with_missing_bms(ttl, start):
    r = run(
        source="generator",
        generator_s=start,
        fault="bms",
        fault_at=start,
        device_ttl=ttl,
        seconds=155,
    )
    commands = [p for p in r["commands"] if p[0] >= start]
    assert commands[0] == (start, 0, "generator-zero")
    assert all(w == 0 for _, w, _ in commands)
    assert r["device_expired_s"] is None
    assert r["generator_reverse"]["peak_w"] > 0
    assert r["generator_reverse"]["end_w"] == 0


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
def test_bms_loss_latches_zero_on_island_even_if_telemetry_recovers(ttl):
    r = run(fault="bms", fault_at=16, restore_s=31, device_ttl=ttl)
    assert (16, 0, "island-zero") in r["commands"]
    assert r["unmet"]["wh"] > 0
    assert r["battery_discharge_wh"] > 0
    assert r["device_expired_s"] is None
    assert r["final_limit_w"] == 0
    assert "release-without-grid" not in r["warnings"]


@pytest.mark.parametrize("fault", ["cerbo", "dongle"])
@pytest.mark.parametrize("retained", [False, True])
def test_expiry_during_outage_is_independent_of_recovery_policy(fault, retained):
    r = run(
        fault=fault, fault_at=16, restore_s=25, device_ttl=10, retained_limit=retained
    )
    assert r["device_expired_s"] == (None if retained else 21)
    assert r["surplus_onset_after_balance_s"] == (None if retained else 21)
    assert r["first_release_observed_s"] == (None if retained else 25)
    assert ("expiry-without-grid" in r["warnings"]) is not retained
    assert (26, 3000, "island-hold") in r["commands"]
    assert r["final_limit_w"] == 3000


@pytest.mark.parametrize("source", ["island", "generator"])
def test_grid_return_requires_fresh_ess_after_meter_outage(source):
    r = run(
        source=source,
        initial_limit_w=0,
        grid_return_s=20,
        fault="meter",
        fault_at=19,
        restore_s=86,
    )
    assert all(w == 0 for t, w, _ in r["commands"] if t < 89)
    assert (89, 3000, "grid-handoff") in r["commands"]
    assert r["final_limit_w"] == 3000


def test_generating_again_only_after_three_consecutive_valid_grid_samples():
    sup = SourceRecovery("lab", RATING, 90)
    assert sup.tick(0, 0, RATING, source="generator").command_watts == 0
    for t, (source, w) in enumerate(
        [
            ("grid", 9000),
            ("grid", 9000),
            ("grid", None),
            ("grid", 9000),
            ("grid", 9000),
            ("generator", 9000),
            ("grid", 9000),
            ("grid", 8000),
            (None, 9000),
            ("grid", 9000),
            ("grid", 3200),
        ],
        1,
    ):
        assert sup.tick(t, w, 0, source=source).command_watts is None
    assert sup.tick(12, 7000, 0, source="grid").command_watts == 3200
    assert sup.tick(13, 9000, 3200, source="generator").command_watts == 0


@pytest.mark.parametrize("source", ["island", "generator", None, "unknown"])
def test_disconnection_at_grid_release_deadline_overrides_fallback(source):
    sup = SourceRecovery("lab", RATING, 90)
    assert sup.tick(0, 4000, RATING, source="grid").command_watts == 4000
    for t in range(1, 57):
        assert sup.tick(t, None, 4000, source="grid").command_watts is None
    plan = sup.tick(57, 8000, 4000, source=source)
    assert plan.target_watts == (4000 if source == "island" else 0)
    assert plan.command_watts in (None, 0, 4000)


@pytest.mark.parametrize(
    "record,observed,at",
    [
        (None, 4000, 4),
        ("bad-json", 4000, 4),
        (Recovery.checkpoint("other", RATING, 4000, 0, 90), 4000, 4),
        (Recovery.checkpoint("lab", RATING, 4000, 0, 10), 4000, 4),
        (Recovery.checkpoint("lab", RATING, 4000, 0, 90), 4000, 101),
        (Recovery.checkpoint("lab", RATING, 4000, 7, 90), 4000, 4),
        (Recovery.checkpoint("lab", RATING, 4000, 0, 90), RATING, 4),
        (Recovery.checkpoint("lab", RATING, 4000, 0, 90), 4500, 4),
    ],
)
def test_ambiguous_ownership_blocks_even_a_generator_cut(record, observed, at):
    sup = SourceRecovery("lab", RATING, 90)
    sup.tick(0, None, None, source=None)
    sup.record = record
    for t in (at, at + 1, at + 5):
        assert sup.tick(t, 0, observed, source="generator").state == "conflict"


def test_no_retry_after_readback_timeout_or_restart():
    sup = SourceRecovery("lab", RATING, 90)
    assert sup.tick(0, 0, RATING, source="generator").command_watts == 0
    for t in [1, 2]:
        assert sup.tick(t, 0, RATING, source="generator").state == "confirming"
    for t in [3, 7, 8]:
        assert sup.tick(t, 0, RATING, source="generator").state == "conflict"


def test_grid_return_ends_frequency_sweep_but_keeps_prior_trip_latched():
    r = run(grid_return_s=10, trip_delay_s=1, derating="rated")
    assert r["first_trip_s"] == 2.5
    assert all(t < 2.5 for t, _, _ in r["commands"])
    assert r["grid_export"]["wh"] == 0


@pytest.mark.parametrize(
    "options",
    [
        dict(policy="unrecognized"),
        dict(grid_return_s=True),
        dict(grid_return_s=0),
        dict(grid_return_s=120),
        dict(source="grid", grid_return_s=10),
        dict(source="generator", grid_return_s=5),
    ],
)
def test_invalid_scenario(options):
    with pytest.raises(ValueError):
        Emergency(**options)


def test_return_requires_explicit_source():
    with pytest.raises(ValueError):
        list(sweep(Emergency(grid_return_s=10)))


def test_zero_cut_during_slow_ramp_exposes_second_response_delay():
    case = Emergency(fault="bms", fault_at=16, restore_s=25, gradient=0.5)
    legacy = simulate(case)
    protected = simulate(replace(case, policy="source"))
    assert protected["unabsorbed"]["wh"] > legacy["unabsorbed"]["wh"]
    assert protected["battery_discharge_wh"] > 0
    # Isolate the effect of restarting the simulated delay when the target changes.
    fast = replace(case, delay_s=0)
    assert simulate(replace(fast, policy="source"))["unabsorbed"][
        "wh"
    ] == pytest.approx(simulate(fast)["unabsorbed"]["wh"], abs=0.001)


def test_bms_cut_reports_deficit_instead_of_masking_it():
    r = run(fault="bms", fault_at=16)
    assert r["unmet"]["wh"] == pytest.approx(84.16667)
    assert r["unmet"]["end_w"] == 3000
    assert r["battery_discharge_wh"] == 0


def test_expired_intent_after_long_outage_cannot_authorize_a_new_command():
    r = run(source="generator", fault="cerbo", fault_at=16, restore_s=110)
    assert "ownership-conflict" in r["warnings"]
    assert "expiry-without-grid" in r["warnings"]
    assert all(t < 16 for t, _, _ in r["commands"])


def test_no_second_release_if_link_lost_before_grid_acknowledgement():
    sup = SourceRecovery("lab", RATING, 90)
    sup.tick(0, 4000, RATING, source="grid")
    for t in range(1, 58):
        plan = sup.tick(t, None, 4000, source="grid")
    assert plan.command_watts == RATING
    assert sup.tick(62, 0, 4000, source="generator").state == "conflict"
    assert sup.tick(63, 0, 4000, source="generator").command_watts is None


@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
def test_generator_transfer_during_outage_rechecks_the_limit_before_cutting(ttl):
    r = run(
        source="generator",
        generator_s=10,
        device_ttl=ttl,
        fault="dongle",
        fault_at=7,
        restore_s=14,
    )
    assert all(t < 7 or t >= 15 for t, _, _ in r["commands"])
    assert (15, 0, "generator-zero") in r["commands"]
    assert all(w == 0 for t, w, _ in r["commands"] if t >= 10)


def test_tighter_island_cap_survives_reboot_and_larger_proposal():
    sup = SourceRecovery("lab", RATING, 90)
    sup.tick(0, 1000, RATING, source="grid")
    assert sup.tick(1, 14000, 1000, source="island").target_watts == 1000
    assert sup.tick(16, 14000, 1000, source="island").state == "checking"
    assert sup.tick(17, 14000, 1000, source="island").target_watts == 1000
    assert sup.tick(18, 500, 1000, source="island").command_watts == 500


@pytest.mark.parametrize(
    "time,readback", [(1, 0), (0, 0), (True, 0), (2, -1), (2, 30001), (2, False)]
)
def test_invalid_sample_after_generator_cut_cannot_release_the_limit(time, readback):
    planner = SourceRecovery("lab", RATING, 90)
    assert planner.tick(1, None, RATING, source="generator").command_watts == 0
    bad = planner.tick(time, RATING, readback, source="grid")
    assert bad.state == "conflict" and bad.command_watts is None
    for t in range(3, 10):
        assert planner.tick(t, RATING, 0, source="grid").command_watts is None


@pytest.mark.parametrize("gap", [0, 7, True, 1.5])
def test_grid_requalification_requires_a_bounded_integer_gap(gap):
    with pytest.raises(ValueError, match="fresh proposals"):
        SourceRecovery("lab", RATING, 90, proposal_gap=gap)
