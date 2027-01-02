"""Reserve optimizer simulations."""

import pytest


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
