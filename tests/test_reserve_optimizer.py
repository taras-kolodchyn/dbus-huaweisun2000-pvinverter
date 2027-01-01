"""Offline comparisons must pay for battery relief on the same load trace."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


@pytest.mark.parametrize(
    "hours,reserve,previous_ws",
    [
        (8, 0, 150360550),
        (8, 25, 116495350),
        (8, 50, 100949800),
        (25, 50, 684543450),
    ],
)
def test_no_larger_pulse_at_zero_or_elsewhere(hours, reserve, previous_ws):
    from simulate_write_budget import run

    data = run("staircase", hours * 3600, recovery_percent=reserve)
    candidate = data["candidate"]
    assert candidate["zero_load_peak_w"] <= 1200
    assert candidate["load_drop_peak_w"] <= 1200
    previous = data["paired"]
    assert previous["discharge_ws"] == previous_ws
    assert previous["zero_load_peak_w"] == 1400
    for key in (
        "writes",
        "hour_peak",
        "day_peak",
        "peak_export_w",
        "export_ws",
        "discharge_ws",
        "zero_load_export_ws",
    ):
        assert candidate[key] <= previous[key], key
    assert candidate["cap_above_request_count"] == 0
    assert data["optimized"] == candidate


def test_lead_stays_in_its_hour_and_never_borrows_an_expiring_slot():
    from write_budget import HOUR, WriteBudget

    budget = WriteBudget(hourly=120, daily=7, recovery_percent=50)
    assert budget.admit(5000, 30000, 0)
    budget.advance(HOUR - 90000)
    assert not budget.can_lead_cut(HOUR - 1000)
    assert not budget.can_lead_cut(HOUR + 4000)
    assert budget.can_lead_cut(HOUR + 5000)
    assert not budget.can_lead_cut(HOUR - 90000)
    assert budget.admit(HOUR - 50000, 0, 11700)
    assert budget.can_lead_cut(HOUR + 5000)
    assert budget.admit(HOUR - 10000, 11700, 0)
    assert not budget.can_lead_cut(HOUR + 5000)  # Four ordinary slots left.


def test_lead_needs_enough_plateau_energy_and_a_nonzero_step():
    from simulate_write_budget import plan_plateau

    tail = [8950, 5950, 2950, 0]
    cycle = [11950] * 18 + tail
    plan = plan_plateau(cycle, 30000, 1500, 3500)
    assert (plan.limit, plan.cut, plan.cut_ms) == (11900, 8500, 119000)
    for invalid in (
        [],
        [11950] * 18,
        [11950] * 9 + tail,
        [11950] * 18 + [0],
        [11950] * 18 + [8950, 9050, 2950, 0],
        [12000] * 18 + tail,
        [11950] * 121 + tail,
    ):
        assert plan_plateau(invalid, 0, 1500, 3500) is None
    assert plan_plateau(cycle, 0, 150, 3500) is None
    assert plan_plateau(cycle, 0, 3000, 3500) is None


def test_earlier_load_loss_is_scored_even_when_startup_has_a_larger_peak(monkeypatch):
    import simulate_write_budget as sim

    original = sim.conditions

    def early_drop(name, tick):
        return (14000, 9000) if 12355 <= tick < 12360 else original(name, tick)

    monkeypatch.setattr(sim, "conditions", early_drop)
    data = sim.run("staircase")
    assert data["candidate"]["peak_export_w"] == data["coarse"]["peak_export_w"]
    assert data["candidate"]["load_drop_peak_w"] == 1400
    assert "load_drop_peak_w" in data["rejected_by"]
    assert data["optimized"]["load_drop_peak_w"] == 1200


def test_every_second_of_the_staircase_respects_the_previous_export(monkeypatch):
    import simulate_write_budget as sim
    from write_budget import WriteBudget

    dispatch = sim.dispatch
    commands = {}

    def trace(budget, ms, cap, wish, renew, aware, sample):
        value = dispatch(budget, ms, cap, wish, renew, aware, sample)
        if value is not None:
            if sample is None:
                assert 0 < value < cap
            commands[ms // 1000] = value
        return value

    monkeypatch.setattr(sim, "dispatch", trace)

    def observe(protect):
        commands.clear()
        stats = sim.replay(
            "staircase",
            28800,
            1500,
            WriteBudget(recovery_percent=50),
            optimize=True,
            protect_zero=protect,
        )
        ac, cap = 14000, 30000
        export = []
        for t in range(28800):
            _, demand = sim.conditions("staircase", t)
            cap = commands.get(t, cap)
            ac += max(-1500, min(1500, cap - ac))
            export.append(max(0, ac - demand))
        assert sum(export) == stats["export_ws"]
        assert len(commands) == stats["writes"]
        return export, commands.copy()

    before, old = observe(False)
    after, new = observe(True)
    assert all(a <= b for a, b in zip(after, before, strict=True))
    assert len(new) == len(old) == 1062
    assert new[12300] == 11900  # Demand returned at 12270.
    assert new[12359] == 8500 and 12360 not in new
    assert new[12365] == 2700 and new[12375] == 0
    assert after[12375] == 1200 < before[12375] == 1400
    for previous, current in zip(old, new, strict=True):
        assert previous - current in (0, 1)
        if previous != current:
            assert previous // 3600 == current // 3600
            assert new[current] == old[previous] > 0


@pytest.mark.parametrize("restart", [12301, 12358, 12359])
def test_restart_cancels_forecast_and_selector_catches_a_shifted_peak(
    tmp_path, restart
):
    from simulate_write_budget import run

    result = run("staircase", 12420, restart_at=restart, checkpoint=tmp_path / "state")
    assert result["candidate"]["early_cuts"] == 0
    assert result["candidate"]["zero_load_peak_w"] == 1200
    assert "load_drop_peak_w" in result["rejected_by"]
    assert result["optimized"]["load_drop_peak_w"] == 1200


@pytest.mark.parametrize("change", ["cloud", "gap", "unsettled", "cap", "request"])
def test_lead_is_cancelled_on_missing_or_inconsistent_evidence(change):
    from simulate_write_budget import CycleRecovery
    from write_budget import BatterySample, WriteBudget

    recovery = CycleRecovery(1500)
    budget = WriteBudget()
    cycle = [11950] * 18 + [8950, 5950, 2950] + [0] * 3
    for i, request in enumerate([0] + cycle * 2 + cycle[:18]):
        if i == 66 and change == "gap":
            break
        if i == 66 and change == "request":
            request -= 1
        cap = 11900 if i > 55 else 0
        sample = BatterySample(i * 5000, cap, cap, 14000, 0, request)
        budget.advance(sample.ms)
        recovery.observe(sample, budget)
        limit = recovery.plateau_limit(sample, True, 3500, budget)
        if i == 55:
            assert limit == 11900
    cap = 11700 if change == "cap" else 11900
    output = 11800 if change == "unsettled" else cap
    available = 11900 if change == "cloud" else 14000
    assert recovery.lead_cut(334000, cap, output, available) is None
    assert recovery.lead_cut(335000, 11900, 11900, 14000) is None


@pytest.mark.parametrize("reserve", [0, 25, 50])
def test_fast_staircase_saves_discharge_without_higher_export_or_more_attempts(reserve):
    from simulate_write_budget import run

    result = run("staircase", recovery_percent=reserve)
    before = result["battery_aware"]
    assert before["extra_discharge_wh"] > 0
    after = result["optimized"]
    assert after["discharge_wh"] < before["discharge_wh"]
    assert after["export_wh"] <= before["export_wh"]
    assert after["writes"] <= before["writes"]
    assert after["hour_peak"] <= before["hour_peak"]
    assert after["day_peak"] <= before["day_peak"]
    assert after["cap_above_request_count"] == 0
    if not reserve:
        assert after["recoveries"] == 0


@pytest.mark.parametrize(
    "hours,reserve,previous_ws,allowed_writes,allowed_export_ws",
    [
        (8, 0, 150422950, 732, 658800),
        (8, 25, 116548150, 902, 804000),
        (8, 50, 100958500, 1062, 991200),
        (25, 50, 684604250, 1220, 1042800),
    ],
)
def test_recover_lost_rises_before_selection(
    hours, reserve, previous_ws, allowed_writes, allowed_export_ws
):
    from simulate_write_budget import run

    # Retain the lower discharge of 7879bdb and 145462f in each run,
    # with the attempt and export ceilings of 145462f.
    result = run("staircase", hours * 3600, recovery_percent=reserve)
    trial = result["candidate"]
    assert trial["discharge_ws"] <= previous_ws
    assert trial["discharge_ws"] < result["coarse"]["discharge_ws"]
    assert trial["writes"] <= allowed_writes
    assert trial["export_ws"] <= allowed_export_ws
    assert trial["peak_export_w"] <= 3500
    assert trial["hour_peak"] <= result["coarse"]["hour_peak"]
    assert trial["day_peak"] <= min(allowed_writes, 1176)
    assert trial["cap_above_request_count"] == 0
    assert result["selected_policy"] == "candidate"
    assert (trial["cycle_rises"] > 0) == (reserve == 25)


def test_paired_cuts_preserve_the_attempt_trace_and_leave_room_for_noise(monkeypatch):
    import simulate_write_budget as sim

    original = sim.conditions

    def slightly_lower(name, tick):
        pv, load = original(name, tick)
        return pv, load - int(12250 <= tick < 12255)

    monkeypatch.setattr(sim, "conditions", slightly_lower)
    result = sim.run("staircase")
    coarse, trial = result["coarse"], result["candidate"]
    assert trial["paired_cuts"] > 0
    assert trial["discharge_ws"] < coarse["discharge_ws"]
    for key in ("writes", "cuts", "raises", "renewals", "hour_peak", "day_peak"):
        assert trial[key] == coarse[key]
    assert trial["export_ws"] <= coarse["export_ws"]
    assert trial["peak_export_w"] <= coarse["peak_export_w"]
    assert trial["cap_above_request_count"] == 0


def test_pair_must_pay_for_the_zero_tail_and_fit_the_observed_peak():
    from simulate_write_budget import paired_limits

    history = [11950, 8950, 5950, 2950, 0]
    assert paired_limits(history, 1500, 1400) == (8500, 2900)
    assert paired_limits(history, 1500, 1399) is None
    assert paired_limits(history, 150, 3500) is None  # Cannot settle.
    # A shorter fall from the top ties the coarse run on both energies.
    assert paired_limits([10350, *history[1:]], 1200, 3500) is None
    assert paired_limits(history, 2600, 3500) is None  # Adds export.
    assert paired_limits(history[:-1], 1500, 3500) is None
    assert paired_limits(history[:-1] + [300], 1500, 3500) is None
    assert paired_limits(history[:3] + [2750, 0], 1500, 3500) is None
    assert paired_limits(history[:3] + [2650, 0], 1500, 3500) is None


@pytest.mark.parametrize(
    "change,expected",
    [
        ("match", 2900),
        ("gap", 5700),
        ("cloud", 5700),
        ("unsettled", 2700),
        ("pressure", 5700),
        ("changed", 5400),
        ("zero", 0),
    ],
)
def test_second_cut_needs_fresh_confirmation(change, expected):
    from simulate_write_budget import FallingRequests
    from write_budget import BatterySample

    history = FallingRequests()
    for i, w in enumerate([11950, 8950, 5950, 2950, 0] * 2 + [11950]):
        history.filter(5 * i, w, 11700, 1500)

    def step(t, cap, request, output, pressure=True):
        sample = BatterySample(t * 1000, cap, output, 14000, 0, request)
        proposal = history.filter(t, request, output, 1500, conserve=pressure)
        return history.refine(sample, proposal, 1500, 3500, pressure)

    assert step(55, 11700, 8950, 11700) == 8500
    tick = 65 if change == "gap" else 60
    watts = {"changed": 5650, "zero": 0}.get(change, 5950)
    actual = {"cloud": 4000, "unsettled": 8400}.get(change, 8500)
    assert step(tick, 8500, watts, actual, change != "pressure") == expected
    assert history.paired_cuts == int(change == "match")


@pytest.mark.parametrize(
    "restart,descent",
    [
        (None, [(12240, 8500), (12245, 2900)]),
        (12241, [(12240, 8500), (12245, 5700), (12250, 2700)]),
        (12246, [(12240, 8500), (12245, 2900)]),
    ],
)
def test_previous_policy_forgets_a_pending_pair_and_keeps_the_actual_limit(
    monkeypatch, tmp_path, restart, descent
):
    import simulate_write_budget as sim
    from write_budget import WriteBudget

    commands = []
    dispatch = sim.dispatch

    def trace(budget, ms, cap, wish, renew, aware, sample):
        value = dispatch(budget, ms, cap, wish, renew, aware, sample)
        if value is not None and ms >= 12240000:
            commands.append((ms // 1000, value))
        return value

    monkeypatch.setattr(sim, "dispatch", trace)
    result = sim.replay(
        "staircase",
        12301,
        1500,
        WriteBudget(recovery_percent=50),
        optimize=True,
        protect_zero=False,
        restart_at=restart,
        checkpoint=tmp_path / "state" if restart is not None else None,
    )
    assert commands == descent + [(12255, 0), (12300, 11700)]
    assert result["peak_export_w"] == 3500
    assert result["paired_cuts"] == int(restart != 12241)
    assert result["cap_above_request_count"] == 0


def test_unexpected_deeper_drop_needs_no_extra_cut_with_zero_protection(
    monkeypatch,
):
    import simulate_write_budget as sim

    original = sim.conditions

    def deeper(name, tick):
        pv, load = original(name, tick)
        return pv, load - 100 if 12250 <= tick < 12255 else load

    monkeypatch.setattr(sim, "conditions", deeper)
    result = sim.run("staircase")
    assert result["candidate"]["cap_above_request_count"] == 0
    assert result["paired"]["cuts"] == result["coarse"]["cuts"] + 1
    assert "writes" in result["paired_rejected_by"]
    assert result["candidate"]["cuts"] == result["coarse"]["cuts"]
    assert result["optimized"] == result["candidate"]


@pytest.mark.parametrize("change", ["gap", "cloud", "rebound", "cut", "zero"])
def test_cycle_plan_needs_matching_samples_and_cancels_on_change(change):
    from simulate_write_budget import CycleRecovery
    from write_budget import BatterySample, WriteBudget

    budget = WriteBudget(hourly=120, daily=16, recovery_percent=25)
    for i in range(15):
        assert budget.admit(i, 30000 - i, 29999 - i)
    policy = CycleRecovery(1500)
    cycle = [11950] * 18 + [8950, 5950, 2950] + [0] * 3

    def feed(tick, request, available=14000):
        ms = 5000 * tick
        budget.advance(ms)
        sample = BatterySample(ms, 0, 0, available, request, request)
        return policy.observe(sample, budget)

    for i, watts in enumerate([0] + cycle * 2, start=1):
        assert feed(i, watts) is None
    for i in range(50, 56):
        assert feed(i, 11950) is None  # No forecast in the rise hold.
    assert feed(56, 11950) == 8700
    t = 58 if change == "gap" else 57
    watts = {"rebound": 13000, "cut": 3900, "zero": 0}.get(change, 11950)
    assert feed(t, watts, 6000 if change == "cloud" else 14000) is None
    assert feed(t + 1, 11950) is None


@pytest.mark.parametrize(
    "cycle,rate",
    [
        ([11950] * 18 + [8950, 5950, 2950, 0], 150),  # Slow ramp.
        ([11950] * 6 + [8950, 5950, 2950, 0], 1500),  # Hold lasts the whole pulse.
        ([11950] * 18 + [8950, 9050, 2950, 0], 1500),  # Rebound.
        ([11950] * 18 + [8950, 5950, 250, 0], 1500),  # Rounds to zero.
        ([11950] * 18 + [8350, 5950, 2950, 0], 1500),  # More than 3 kW.
        ([11950] * 18 + [8950, 1950, 1650, 0], 900),  # Ramp spans two drops.
        ([6050] * 18 + [3050, 2050, 1050, 0], 1500),  # Less energy per write.
        ([11950] * 121 + [8950, 5950, 2950, 0], 1500),  # History bound.
    ],
)
def test_cycle_plan_rejects_unsuitable_repetitions(cycle, rate):
    from simulate_write_budget import CycleRecovery
    from write_budget import BatterySample, WriteBudget

    budget = WriteBudget(hourly=100, daily=16, recovery_percent=25)
    for i in range(15):
        assert budget.admit(i, 30000 - i, 29999 - i)
    policy = CycleRecovery(rate)
    for tick, watts in enumerate([0] + cycle * 3, start=1):
        ms = tick * 5000
        budget.advance(ms)
        sample = BatterySample(ms, 0, 0, 14000, watts, watts)
        assert policy.observe(sample, budget) is None


def test_restart_relearns_cycles_and_never_bypasses_the_rise_hold(
    tmp_path, monkeypatch
):
    import simulate_write_budget as sim
    from write_budget import WriteBudget

    commands = []
    dispatch = sim.dispatch

    def trace(budget, ms, cap, wish, renew, aware, sample):
        value = dispatch(budget, ms, cap, wish, renew, aware, sample)
        if value is not None:
            commands.append((ms // 1000, value))
        return value

    monkeypatch.setattr(sim, "dispatch", trace)

    # A small daily allowance creates pressure after two complete cycles.
    def replay(restart):
        commands.clear()
        return sim.replay(
            "staircase",
            430,
            1500,
            WriteBudget(hourly=120, daily=16, recovery_percent=25),
            optimize=True,
            restart_at=restart,
            checkpoint=tmp_path / "state" if restart is not None else None,
        )

    assert replay(None)["cycle_rises"] == 1
    assert commands[-2:] == [(375, 0), (420, 8700)]
    assert replay(380)["cycle_rises"] == 0
    assert commands[-2:] == [(375, 0), (420, 11700)]


def test_cycle_pressure_respects_exact_boundaries_and_expiring_attempts():
    from write_budget import DAY, WriteBudget

    budget = WriteBudget(hourly=120, daily=16, recovery_percent=25)
    for i in range(15):
        assert budget.admit(i, 30000 - i, 29999 - i)
    assert not budget.cycle_pressure(0, 5)
    assert not budget.cycle_pressure(120001, 5)
    assert budget.cycle_pressure(120000, 5)
    budget.advance(DAY - 120000)
    assert not budget.cycle_pressure(120000, 5)
    assert budget.status()["day"] == 15


def test_post_overrun_conservation_ends_after_one_hour():
    from write_budget import DAY, HOUR, WriteBudget

    budget = WriteBudget(hourly=30, daily=32)
    for i in range(9):
        assert budget.admit(i, 29999, 29999, renew=True)
    for i in range(1, 25):
        assert budget.admit(DAY - 200000 + i, 29999, 29999, renew=True)
    budget.advance(DAY - 1)
    assert budget.should_conserve()
    budget.advance(DAY)
    assert budget.should_conserve()
    # Leave room in the new day without letting the history go idle.
    for i in range(1, 7):
        assert budget.admit(DAY + 550000 * i, 29999, 29999, renew=True)
    budget.advance(DAY + HOUR - 2)
    assert budget.status()["day"] == 30
    assert budget.should_conserve()
    budget.advance(DAY + HOUR - 1)
    assert not budget.should_conserve()


def test_reserve_goes_to_longer_loads_when_short_and_long_cycles_compete():
    from simulate_write_budget import run

    result = run("mixed-pulses", 3600, hourly=12, daily=80)
    before, after = result["battery_aware"], result["optimized"]
    assert 0 < after["recoveries"] <= before["recoveries"]
    assert after["discharge_wh"] < before["discharge_wh"]
    assert after["writes"] <= before["writes"]
    assert after["export_wh"] <= before["export_wh"]


@pytest.mark.parametrize(
    "metric",
    [
        "export_ws",
        "peak_export_w",
        "writes",
        "hour_peak",
        "day_peak",
        "cap_above_request_count",
        "discharge_ws",
    ],
)
def test_one_watt_second_or_one_extra_command_is_enough_to_reject(metric):
    from simulate_write_budget import regressions

    base = dict(
        export_ws=100,
        peak_export_w=10,
        writes=3,
        hour_peak=1,
        day_peak=2,
        cap_above_request_count=0,
        discharge_ws=500,
    )
    trial = dict(base, discharge_ws=100)
    assert not regressions(base, trial)
    trial[metric] = base[metric] + 1
    assert regressions(base, trial) == [metric]
    assert regressions(base, base) == ["discharge_ws"]


def test_pressure_cannot_advance_a_shutdown_or_spend_more_than_one_load_step():
    from simulate_write_budget import FallingRequests

    for tail, expected in [(0, 6000), (2400, 6000), (3000, 3000), (4400, 4400)]:
        observed = FallingRequests()
        for i, watts in enumerate([12000, 9000, 6000, tail, 0] * 2 + [12000, 9000]):
            assert observed.filter(i * 5, watts, 9000, 1500, conserve=True) == watts
        assert observed.filter(60, 6000, 9000, 1500, conserve=True) == expected


def test_pressure_never_rounds_a_nonzero_prediction_down_to_shutdown():
    from simulate_write_budget import FallingRequests

    history = FallingRequests()
    for i, watts in enumerate([7000, 4000, 2000, 250, 0] * 2 + [7000, 4000]):
        history.filter(i * 5, watts, 4000, 1500, conserve=True)
    assert history.filter(60, 2000, 4000, 1500, conserve=True) == 2000


def test_a_small_rise_can_only_spend_reserve_after_contiguous_evidence():
    from simulate_write_budget import ReservePriority
    from write_budget import BatterySample

    policy = ReservePriority(1500)

    def request(t, wish):
        current = BatterySample(t, 3000, 3000, 9000, 6000, 9000)
        return policy.filter(current, wish, True)

    assert request(0, 4200) == 3000
    assert request(5000, 4200) == 3000
    assert request(15000, 4200) == 3000  # gap
    assert request(20000, 4500) == 3000  # target changed
    assert request(25000, 4500) == 3000
    assert request(30000, 4500) == 4500
    assert request(35000, 0) == 0
    assert request(40000, 4500) == 3000
    assert request(45000, 6000) == 6000
    assert request(50000, 3900) == 3900  # below minimum, budget decides


def test_empty_reserve_never_invents_recovery_opportunities():
    from simulate_write_budget import run

    data = run("mixed-pulses", 3600, hourly=12, daily=80, recovery_percent=0)
    assert data["candidate"]["reserve_holds"] == 0
    assert data["candidate"]["recoveries"] == 0
    assert data["candidate"]["renewals"] == data["adaptive"]["renewals"] > 0
    assert data["selected_policy"] == "battery_aware"


def test_slow_pulses_cannot_trade_extra_export_for_reduced_discharge():
    from simulate_write_budget import run

    data = run("mixed-pulses", 3600, hourly=12, daily=80, rate=150)
    assert data["candidate"]["export_ws"] <= data["battery_aware"]["export_ws"]
    assert data["candidate"]["reserve_holds"] == 0


def test_pressure_does_not_group_a_step_slower_than_the_request_cadence():
    from simulate_write_budget import FallingRequests

    observed = FallingRequests()
    for i, watts in enumerate([12000, 9000, 6000, 3000, 0] * 2 + [12000, 9000]):
        observed.filter(i * 5, watts, 6200, 150, conserve=True)
    assert observed.filter(60, 6000, 6200, 150, conserve=True) == 6000


@pytest.mark.parametrize(
    "seconds,reserve",
    [
        (3600, 25),  # The 150 attempts fit exactly.
        (3600, 50),  # The first hour has 30 unused attempts.
        (10800, 50),  # Sustained activity, ample room in both windows.
        (28800, 75),  # 1,200 attempts fit within the 1,260 daily allowance.
        (28800, 67),  # Only two attempts to spare at the end of the run.
        (28800, 68),
        (28800, 69),
        (28800, 70),
        (28800, 80),
    ],
)
def test_unused_reserve_never_costs_a_premature_fast_cut(seconds, reserve):
    from simulate_write_budget import run

    data = run("staircase", seconds, recovery_percent=reserve)
    reference = data["battery_aware"]
    trial = data["candidate"]
    assert reference["deferred"] == 0
    assert trial["discharge_ws"] == reference["discharge_ws"]
    assert trial["grouped_cuts"] == 0
    assert trial["writes"] == reference["writes"]
    assert trial["export_ws"] == reference["export_ws"]
    assert data["rejected_by"] == ["discharge_ws"]
    assert data["selected_policy"] == "battery_aware"
    assert data["optimized"] == data["battery_aware"]


@pytest.mark.parametrize("reserve", [67, 75, 78, 94, 100])
def test_daily_overrun_alone_cannot_trigger_unproductive_cuts(reserve):
    from simulate_write_budget import replay
    from write_budget import WriteBudget

    baseline, trial = (
        replay(
            "staircase",
            90000,
            1500,
            WriteBudget(recovery_percent=reserve),
            battery_aware=True,
            optimize=optimize,
        )
        for optimize in (False, True)
    )
    assert baseline["deferred"] > 0
    assert trial["discharge_ws"] <= baseline["discharge_ws"]
    assert trial["writes"] <= baseline["writes"]


def test_ending_during_conservation_does_not_claim_a_future_saving():
    from simulate_write_budget import run

    data = run("staircase", 14400, recovery_percent=50)
    reference = data["battery_aware"]
    trial = data["candidate"]
    assert trial["writes"] < reference["writes"]
    assert trial["discharge_ws"] > reference["discharge_ws"]
    assert data["rejected_by"] == ["discharge_ws"]
    assert data["optimized"] == reference


def test_daily_fill_alone_cannot_justify_a_costly_cut():
    from write_budget import WriteBudget

    budget = WriteBudget(hourly=12, daily=16)
    for i in range(12):
        assert budget.admit(i * 900000, 30000 - i, 29999 - i)
    assert budget.reserve_pressure(percent=75)
    assert not budget.should_conserve()
    # Repeating three recent attempts would exceed the two remaining slots.
    for i in range(12, 14):
        assert budget.admit(9900000 + i, 30000 - i, 29999 - i)
    assert budget.should_conserve()
    # One slot cannot cover both the cut and the subsequent increase.
    assert budget.admit(9900014, 29986, 29985)
    assert not budget.should_conserve()


@pytest.mark.parametrize("window", [3600000, 86400000])
def test_projected_attempts_discount_slots_expiring_by_the_next_rise(window):
    from write_budget import WriteBudget

    budget = WriteBudget(
        hourly=12 if window == 3600000 else 100,
        daily=12 if window == 86400000 else 100,
    )
    for i in range(4):
        assert budget.admit(i * 1000, 30000 - i, 29999 - i)
    for i in range(4, 9):
        assert budget.admit(window - 50000 + i, 30000 - i, 29999 - i)
    # All nine attempts still count. Two expire within the forecast,
    # leaving exactly enough room to repeat the last five attempts.
    budget.advance(window - 30000 + 999)
    assert budget.should_conserve()
    budget.advance(window - 30000 + 1000)
    assert not budget.should_conserve()
    assert budget.status()["writes"] == budget.status()["day"] == 9
    assert budget.admit(window - 30000 + 1001, 29991, 0)


def test_stale_attempts_cannot_trigger_a_speculative_cut_after_idle():
    from write_budget import WriteBudget

    budget = WriteBudget(hourly=12, daily=12)
    for i in range(13):
        assert budget.admit(i * 10000, 30000 - i, 29999 - i)
    assert budget.should_conserve()
    budget.advance(720000)
    assert budget.reserve_pressure()
    assert not budget.should_conserve()
    assert budget.admit(720000, 29987, 0)


@pytest.mark.parametrize("restart", [None, 2879, 2941, 9551])
def test_budget_separation_and_no_replayed_rise_across_a_restart(restart, tmp_path):
    from simulate_write_budget import run

    result = run(
        "staircase",
        14400,
        restart_at=restart,
        checkpoint=tmp_path / "state" if restart is not None else None,
    )
    trial = result["candidate"]
    assert trial["writes"] == trial["raises"] + trial["cuts"] + trial["renewals"]
    assert trial["cap_above_request_count"] == 0
    assert result["optimized"]["export_ws"] <= result["battery_aware"]["export_ws"]
    assert result["optimized"]["writes"] <= result["battery_aware"]["writes"]
    if restart is not None:
        assert list(tmp_path.iterdir()) == [tmp_path / "state"]


@pytest.mark.parametrize("window, expires", [("hourly", 3600000), ("daily", 86400000)])
def test_pressure_follows_the_rolling_window_and_counts_renewals(window, expires):
    from write_budget import WriteBudget

    # Six attempts including reserve. Four are below 75%, five are above it.
    budget = WriteBudget(**{window: 4}, recovery_percent=50)
    for i in range(4):
        assert budget.admit(i, 30000 - i, 29999 - i)
    assert not budget.reserve_pressure(percent=75)
    assert budget.admit(4, 29996, 29996, renew=True)
    assert budget.reserve_pressure(percent=75)
    assert not budget.reserve_pressure()
    budget.advance(expires)
    assert not budget.reserve_pressure(percent=75)


def test_renewal_and_zero_always_win_during_a_small_rise_hold():
    from simulate_write_budget import ReservePriority, dispatch
    from write_budget import BatterySample, WriteBudget

    budget = WriteBudget(hourly=2, recovery_percent=50)
    assert budget.admit(0, 30000, 6000)
    assert budget.admit(1000, 6000, 3000)
    priority = ReservePriority(1500)
    sample = BatterySample(601000, 3000, 3000, 9000, 1200, 4200)
    wish = priority.filter(sample, 4200, True)
    assert dispatch(budget, 601000, 3000, wish, True, True, sample) == 3000
    assert dispatch(budget, 602000, 3000, 0, False, True, None) == 0
    assert budget.status()["renewals"] == 1
    assert budget.status()["over_budget"] == 2


def test_no_optimistic_result_from_an_invalid_limit_comparison():
    from simulate_write_budget import regressions

    unsafe = dict(
        export_ws=100,
        peak_export_w=10,
        writes=3,
        hour_peak=1,
        day_peak=2,
        cap_above_request_count=1,
        discharge_ws=500,
    )
    assert regressions(unsafe, dict(unsafe, discharge_ws=400)) == [
        "cap_above_request_count"
    ]
