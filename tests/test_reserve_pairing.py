"""Reserve pairing simulations."""

import pytest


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
