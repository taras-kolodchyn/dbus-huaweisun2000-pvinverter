"""Exercise rolling windows and compare dispatch policies on identical PV traces."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


def budget(**options):
    from write_budget import WriteBudget

    return WriteBudget(**options)


def test_exhausted_allowance_never_delays_a_cut_and_counts_excess():
    b = budget(hourly=2, daily=3)
    assert b.admit(0, 30000, 9000)
    assert b.admit(60000, 9000, 9300)
    assert not b.admit(120000, 9300, 12000)
    assert b.admit(120001, 9300, 0)
    assert not b.admit(3600000, 0, 4500)
    assert b.admit(86400000, 0, 4500)
    assert b.status()["over_budget"] == 1
    assert b.status()["day"] == 3


def test_exact_sliding_hour_and_day_do_not_reset_on_calendar_boundaries():
    b = budget(hourly=1, daily=2)
    assert b.admit(1000, 30000, 1000)
    assert not b.admit(3600999, 1000, 1600)
    assert b.admit(3601000, 1000, 1600)
    assert not b.admit(86400999, 1600, 3000)
    assert b.admit(86401000, 1600, 2000)


def test_coalescing_obeys_fresh_target_and_never_replays_a_superseded_raise():
    b = budget(hourly=4, daily=50)
    assert b.admit(0, 30000, 2000)
    assert not b.admit(1000, 2000, 2500)
    assert b.admit(5000, 2000, 2300)
    # At half budget the minimum separation increases from 5 to 15 seconds.
    assert not b.admit(10000, 2300, 3000)
    assert not b.admit(20000, 2300, 2300)
    assert b.admit(21000, 2300, 100)
    assert b.status()["writes"] == 3
    assert not b.admit(37000, 100, 3000)
    assert b.admit(51000, 100, 2500)


def test_checkpoint_validates_readback_clock_and_retains_deadlines(tmp_path):
    b = budget(hourly=2, daily=10)
    b.admit(1000, 30000, 3000)
    p = tmp_path / "state.json"
    b.save(p)
    restored = type(b).resume(p, now_ms=2000, readback=3000)
    assert not restored.admit(31999, 3000, 5100)
    assert restored.admit(32000, 3000, 4900)
    assert not restored.admit(140000, 4900, 6000)
    assert restored.status()["hour"] == 2
    with pytest.raises(ValueError):
        type(b).resume(p, now_ms=3000, readback=3001)
    with pytest.raises(ValueError):
        type(b).resume(p, now_ms=999, readback=3000)
    restored = type(b).resume(p, now_ms=2000, readback=3000)
    assert restored.admit(2001, 3000, 0)
    corrupt = json.loads(p.read_text())
    corrupt["times"] = [1001, 99]
    p.write_text(json.dumps(corrupt))
    with pytest.raises(ValueError):
        type(b).resume(p, now_ms=5000, readback=3000)


@pytest.mark.parametrize(
    "args",
    [(True, 1000, 0), (-1, 0, 0), (100, 5, 30001), (1, 0, -1), (1, 500, float("nan"))],
)
def test_invalid_requests_do_not_consume_a_slot(args):
    b = budget()
    with pytest.raises(ValueError):
        b.admit(*args)
    assert b.status()["writes"] == 0


def test_repeated_and_renewal_commands_are_accounted_separately():
    b = budget(hourly=1)
    b.admit(0, 30000, 100)
    assert not b.admit(600000, 100, 100)
    assert b.admit(600000, 100, 100, renew=True)
    assert b.status()["renewals"] == 1
    assert b.status()["writes"] == 2


def test_comparison_uses_same_load_and_measures_energy_not_just_decisions():
    from simulate_write_budget import run

    data = run("heat-pump", 3600, hourly=12, daily=80)
    raw = data["unbudgeted"]
    guarded = data["adaptive"]
    assert 0 < guarded["writes"] < raw["writes"]
    assert guarded["discharge_wh"] >= raw["discharge_wh"] > 0
    assert 0 <= guarded["export_wh"] <= raw["export_wh"]
    assert guarded["cap_above_request_count"] == 0
    # Protected renewals can exceed the allowance while a rise is blocked.
    assert guarded["renewals"] == 5
    assert guarded["over_budget"] == 5
    assert guarded["hour_peak"] == 12 + guarded["renewals"]
    assert run("heat-pump", 3600, hourly=12, daily=80) == data


def test_reference_must_be_the_reviewed_revision(tmp_path):
    from simulate_write_budget import reference_class

    wrong = tmp_path / "wrong.py"
    wrong.write_text("raise RuntimeError('must never execute')")
    with pytest.raises(ValueError, match="f8480a6"):
        reference_class(wrong)


def test_restart_round_trip_preserves_quota_and_keeps_the_virtual_limit(tmp_path):
    from simulate_write_budget import run

    path = tmp_path / "budget.json"
    data = run("heat-pump", 3600, hourly=12, daily=80, checkpoint=path, restart_at=1800)
    assert json.loads(path.read_text())["counts"]["writes"] >= 12
    assert data["adaptive"]["writes"] == 17
    assert data["adaptive"]["raises"] == 5
    assert data["adaptive"]["cap_above_request_count"] == 0
    assert data["adaptive"]["over_budget"] == 5
    assert data["restart_at"] == 1800


def test_zero_dispatch_and_deterministic_limit_after_staircase():
    from simulate_write_budget import run

    result = run("staircase", 30, rate=1500)
    assert result["adaptive"]["cuts"] == 4
    assert result["adaptive"]["raises"] == 0
    assert result["adaptive"]["cap_above_request_count"] == 0
    assert result["adaptive"]["writes"] == 4


@pytest.mark.parametrize(
    "options",
    [
        dict(hourly=0),
        dict(daily=True),
        dict(rate=-1),
        dict(restart_at=1),
        dict(seconds=-3),
    ],
)
def test_invalid_simulation_parameters_are_rejected(options):
    from simulate_write_budget import run

    with pytest.raises(ValueError):
        run("clouds", **options)


@pytest.mark.parametrize("rate", [150, 1500])
@pytest.mark.parametrize("scenario", ["heat-pump", "staircase"])
def test_discharge_after_quota_exhaustion_is_bounded_by_a_second_allowance(
    scenario, rate
):
    from simulate_write_budget import run

    result = run(scenario, rate=rate)
    raw = result["unbudgeted"]
    strict = result["adaptive"]
    assert strict["discharge_wh"] > raw["discharge_wh"]
    protected = result["battery_aware"]
    assert raw["discharge_wh"] <= protected["discharge_wh"] < strict["discharge_wh"]
    assert protected["writes"] <= raw["writes"]
    assert protected["export_wh"] <= raw["export_wh"]
    assert protected["cap_above_request_count"] == 0
    assert 0 < protected["recoveries"] <= protected["over_budget"]
    if scenario == "heat-pump":
        assert protected["discharge_wh"] == raw["discharge_wh"]
    else:
        assert protected["writes"] < raw["writes"]


def test_depleted_budget_must_not_leave_the_inverter_at_zero_for_the_next_load():
    from simulate_write_budget import run

    # Four cuts end at zero. A 12 kW load returns at 30 s, so the original
    # 30 s rise hold must still block until t=60, even with spare PV.
    before = run("staircase", 60, hourly=4)
    after = run("staircase", 61, hourly=4)
    assert before["battery_aware"]["raises"] == 0
    assert after["adaptive"]["raises"] == 0
    assert after["battery_aware"]["raises"] == 1
    assert after["battery_aware"]["discharge_wh"] == after["unbudgeted"]["discharge_wh"]


def sample(ms, **changes):
    from write_budget import BatterySample

    data = dict(
        ms=ms, limit=3000, output=3000, available=9000, discharge=6000, request=9000
    )
    return BatterySample(**{**data, **changes})


@pytest.mark.parametrize("window", ["hourly", "daily"])
def test_recovery_counts_every_attempt_and_never_holds_a_cut_or_renewal(window):
    b = budget(**{window: 2}, recovery_percent=50)
    assert b.admit(0, 30000, 6000)
    assert b.admit(1000, 6000, 3000)
    assert not b.admit(26000, 3000, 3000, sample=sample(26000))
    assert b.admit(31000, 3000, 9000, sample=sample(31000))
    assert b.admit(32000, 9000, 3000)
    assert not b.admit(60000, 3000, 3000, sample=sample(60000))
    assert not b.admit(65000, 3000, 9000, sample=sample(65000))
    assert b.admit(66000, 3000, 3000, renew=True)
    assert b.admit(67000, 3000, 0)
    assert b.status()["writes"] == 6
    assert b.status()["recoveries"] == 1
    assert b.status()["over_budget"] == 4


@pytest.mark.parametrize(
    "bad",
    [
        dict(ms=29999),
        dict(available=8999),
        dict(output=2999),
        dict(output=3001),
        dict(limit=3300),
        dict(request=8999),
        dict(discharge=5999),
        dict(discharge=True),
        dict(available=float("nan")),
    ],
)
def test_both_observations_must_support_the_whole_recovery(bad):
    b = budget(hourly=2, recovery_percent=50)
    b.admit(0, 30000, 6000)
    b.admit(0, 6000, 3000)
    assert not b.admit(25000, 3000, 3000, sample=sample(25000))
    invalid = sample(**{"ms": 30000, **bad})
    assert not b.admit(30000, 3000, 9000, sample=invalid)
    assert not b.admit(35000, 3000, 9000, sample=sample(35000))
    assert b.admit(40000, 3000, 9000, sample=sample(40000))


def test_restart_keeps_exhaustion_but_discards_relief_evidence(tmp_path):
    b = budget(hourly=2, recovery_percent=50)
    b.admit(0, 30000, 6000)
    b.admit(0, 6000, 3000)
    b.admit(25000, 3000, 3000, sample=sample(25000))
    path = tmp_path / "state.json"
    b.save(path)
    restored = type(b).resume(path, now_ms=30000, readback=3000)
    for ms in (30000, 35000, 55000):
        assert not restored.admit(ms, 3000, 9000, sample=sample(ms))
    assert restored.admit(60000, 3000, 9000, sample=sample(60000))
    restored.save(path)
    again = type(b).resume(path, now_ms=65000, readback=9000)
    assert again.status()["recoveries"] == 1
    assert again.status()["hour"] == 3


@pytest.mark.parametrize("percent", [-1, 101, True, 0.5])
def test_reject_invalid_reserve(percent):
    with pytest.raises(ValueError):
        budget(recovery_percent=percent)


def test_recovery_needs_material_relief_and_cannot_skip_spacing_or_bridge_a_gap():
    b = budget(hourly=2, recovery_percent=50)
    b.admit(0, 30000, 6000)
    b.admit(0, 6000, 3000)
    for ms, target in [(20000, 9000), (25000, 9000), (30000, 3900), (40000, 9000)]:
        assert not b.admit(ms, 3000, target, sample=sample(ms))
    assert b.admit(45000, 3000, 4000, sample=sample(45000))


def test_cloudy_cycles_conserve_slots_for_sun_without_extra_allowance():
    from simulate_write_budget import run

    result = run("cloudy-pump", recovery_percent=0)
    strict = result["adaptive"]
    aware = result["battery_aware"]
    assert aware["discharge_wh"] < strict["discharge_wh"]
    assert aware["writes"] < strict["writes"]
    assert aware["recoveries"] == aware["over_budget"] == 0
    assert aware["hour_peak"] <= 120 and aware["day_peak"] <= 720
    assert aware["cap_above_request_count"] == 0


def test_slow_repeated_drops_save_attempts_even_without_a_reserve():
    from simulate_write_budget import run

    result = run("staircase", rate=150, recovery_percent=0)
    raw = result["unbudgeted"]
    strict = result["adaptive"]
    aware = result["battery_aware"]
    assert aware["discharge_wh"] - raw["discharge_wh"] < 1500
    assert aware["discharge_wh"] < strict["discharge_wh"]
    assert aware["writes"] < strict["writes"]
    assert aware["export_wh"] <= raw["export_wh"]
    assert aware["recoveries"] == aware["cap_above_request_count"] == 0


def test_fast_response_must_not_anticipate_a_deeper_cut():
    from simulate_write_budget import run

    result = run("staircase", rate=1500, seconds=2400)
    assert result["battery_aware"]["writes"] == result["unbudgeted"]["writes"]
    assert (
        result["battery_aware"]["discharge_wh"] == result["unbudgeted"]["discharge_wh"]
    )


def test_only_repeatable_cuts_inside_the_ramp_can_be_combined():
    from simulate_write_budget import FallingRequests

    history = FallingRequests()
    for start in (0, 25):
        for i, watts in enumerate((12000, 9000, 6000, 3000, 0)):
            assert history.filter(start + 5 * i, watts, 9000, 150) == watts
    assert history.filter(50, 12000, 9000, 150) == 12000
    assert history.filter(55, 9000, 9000, 150) == 9000
    assert history.filter(60, 6000, 9000, 150) == 0
    # A real change of load supersedes the predicted sequence.
    assert history.filter(65, 3100, 9000, 150) == 3100
    assert history.filter(70, 0, 9000, 150) == 0
    for i, watts in enumerate((12000, 9000, 6000)):
        assert history.filter(75 + 5 * i, watts, 9000, 150) == watts


def test_a_missed_or_misdated_sample_cannot_become_valid_later():
    b = budget(hourly=2, recovery_percent=50)
    b.admit(0, 30000, 6000)
    b.admit(0, 6000, 3000)
    # A future timestamp on an unchanged limit is still invalid evidence.
    assert not b.admit(20000, 3000, 3000, sample=sample(25000))
    assert not b.admit(30000, 3000, 9000, sample=sample(30000))
    assert not b.admit(35000, 3000, 9000)
    assert not b.admit(40000, 3000, 9000, sample=sample(40000))
    assert b.admit(45000, 3000, 9000, sample=sample(45000))


def test_no_available_pv_defers_a_rise_but_never_stores_it_for_replay():
    b = budget(recovery_percent=50)
    assert b.admit(0, 30000, 3000)
    assert not b.admit(30000, 3000, 9000, sample=sample(30000, available=3000))
    assert b.status()["no_headroom"] == 1
    assert not b.admit(35000, 3000, 9000, sample=sample(35000, request=4000))
    assert b.admit(40000, 3000, 3900, sample=sample(40000, request=4000))
    assert b.admit(40001, 3900, 0, sample=sample(0))
    assert b.status()["writes"] == 3


def test_legacy_checkpoint_cannot_silently_acquire_a_reserve(tmp_path):
    b = budget(hourly=2, recovery_percent=50)
    b.admit(0, 30000, 6000)
    b.admit(0, 6000, 3000)
    path = tmp_path / "state.json"
    b.save(path)
    data = json.loads(path.read_text())
    data["version"] = 1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        type(b).resume(path, now_ms=1000, readback=3000)
    del data["recovery_percent"]
    del data["counts"]["recoveries"], data["counts"]["no_headroom"]
    path.write_text(json.dumps(data))
    restored = type(b).resume(path, now_ms=1000, readback=3000)
    assert not restored.admit(30000, 3000, 3000, sample=sample(30000))
    assert not restored.admit(35000, 3000, 9000, sample=sample(35000))
    assert restored.status()["hour"] == 2


def test_restart_applies_to_all_local_controllers_before_scoring(tmp_path):
    from simulate_write_budget import run

    # A restart one second before release must invalidate the hold everywhere.
    data = run("staircase", 70, restart_at=59, checkpoint=tmp_path / "budget")
    for policy in ("unbudgeted", "adaptive", "battery_aware"):
        assert data[policy]["writes"] == 4
        assert data[policy]["discharge_wh"] == data["unbudgeted"]["discharge_wh"]


@pytest.mark.parametrize(
    "power, delay, expected", [(6749, 0, 6000), (6750, 0, 3000), (7500, 5, 6000)]
)
def test_cut_prediction_requires_consecutive_samples_and_enough_ramp_time(
    power, delay, expected
):
    from simulate_write_budget import FallingRequests

    history = FallingRequests()
    for i, watts in enumerate([12000, 9000, 6000, 3000, 0] * 2 + [12000, 9000]):
        history.filter(i * 5, watts, power, 150)
    assert history.filter(60 + delay, 6000, power, 150) == expected


def test_unexpected_rebound_after_grouping_still_requires_a_new_hold(monkeypatch):
    import simulate_write_budget as sim

    # Live input changes at 370 s instead of repeating the last two drops.
    # Score the cost of a bad prediction rather than reading the next sample.
    source = sim.conditions

    def interrupted(scenario, tick):
        return (14000, 12000) if tick >= 370 else source(scenario, tick)

    monkeypatch.setattr(sim, "conditions", interrupted)
    before = sim.run("staircase", 400, rate=200)
    after = sim.run("staircase", 401, rate=200)
    assert before["battery_aware"]["grouped_cuts"] == 1
    assert before["battery_aware"]["extra_discharge_wh"] > 0
    assert before["battery_aware"]["raises"] == 3
    assert after["battery_aware"]["raises"] == 4
    assert after["battery_aware"]["cap_above_request_count"] == 0


def test_cli_reports_incremental_discharge_and_respects_zero_reserve(
    monkeypatch, capsys
):
    from simulate_write_budget import main

    monkeypatch.setattr(
        sys, "argv", ["budget", "--scenario", "heat-pump", "--recovery-percent", "0"]
    )
    main()
    (result,) = json.loads(capsys.readouterr().out)
    assert result["adaptive"]["extra_discharge_wh"] == 2605.764
    assert result["battery_aware"]["extra_discharge_wh"] == 2605.764
    assert result["battery_aware"]["recoveries"] == 0


@pytest.mark.parametrize("value", [[], {"version": True}, {"version": 2}])
def test_unknown_checkpoint_cannot_grant_fresh_quota(tmp_path, value):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):
        type(budget()).resume(path, now_ms=0, readback=30000)
