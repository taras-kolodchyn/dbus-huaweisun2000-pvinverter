"""Observable reference behavior captured from 255e207 before splitting the labs."""

import pytest


@pytest.mark.parametrize(
    "regulation,gradient,cap,energy_ws",
    [
        ("total", 0.5, 12000, 1320000),
        ("total", 5, 12000, 1320000),
        ("per-phase", 0.5, 9000, 1048200),
        ("per-phase", 5, 9000, 1059000),
    ],
)
def test_disconnect_preserves_commands_effective_caps_and_output(
    regulation, gradient, cap, energy_ws
):
    from simulate_venus_ess import simulate

    rows = list(
        simulate(scenario="disconnect", regulation=regulation, gradient=gradient)
    )
    commands = [
        (r.second, r.command_watts) for r in rows if r.command_watts is not None
    ]
    renewals = [*range(0, 21, 5), *range(40, 91, 5)]
    assert commands == [(t, cap) for t in renewals] + [(97, 30000)]
    limits = [
        (r.second, r.model_limit_watts)
        for i, r in enumerate(rows)
        if not i or rows[i - 1].model_limit_watts != r.model_limit_watts
    ]
    assert limits == [(0, 30000), (1, cap), (30, 30000), (41, cap), (98, 30000)]
    assert sum(r.model_power_watts for r in rows) == energy_ws


@pytest.mark.parametrize(
    "scenario,rate,export_ws,discharge_ws,writes,peak_w",
    [
        ("heat-pump", 150, 6516350, 172361800, 887, 8750),
        ("heat-pump", 1500, 9746000, 130906750, 887, 7400),
        ("staircase", 150, 45845250, 118693500, 728, 11600),
        ("staircase", 1500, 904800, 100709350, 1062, 3500),
    ],
)
def test_eight_hour_budget_keeps_exact_energy_and_command_totals(
    scenario, rate, export_ws, discharge_ws, writes, peak_w
):
    from simulate_write_budget import run

    report = run(scenario, seconds=28800, rate=rate, recovery_percent=50)["optimized"]
    assert report["export_ws"] == export_ws
    assert report["discharge_ws"] == discharge_ws
    assert report["writes"] == writes
    assert report["peak_export_w"] == peak_w


@pytest.mark.parametrize("fault", ["normal", "refuse", "lost_ack"])
def test_paired_dongle_and_memory_agree_on_limits_and_results(fault):
    from ess_power_model import DIAG, PowerLimitModel

    memory = PowerLimitModel(gradient=5)
    paired = PowerLimitModel(gradient=5)
    with paired.loopback():
        for t in range(22):
            if t == 1:
                assert memory.request(9000) and paired.request(9000)
            options = dict(
                refuse=t == 1 and fault == "refuse",
                lost_ack=t == 1 and fault == "lost_ack",
            )
            memory.step(**options)
            paired.step(**options)
            assert memory.pv == paired.pv, t
            assert {**memory.paths, DIAG + "Transport": "loopback"} == paired.paths, t


def test_unserved_cut_is_recorded_even_without_a_dispatched_command():
    from budget_plant import _Plant

    plant = _Plant(9000)
    plant.apply(0, 9000, 9000)
    plant.apply(1, None, 0)
    plant.respond(9000, 0, 1500)
    report = plant.scores()
    assert report["cap_above_request_count"] == 1
    assert report["writes"] == 1
    assert report["export_ws"] == report["zero_load_peak_w"] == 9000
