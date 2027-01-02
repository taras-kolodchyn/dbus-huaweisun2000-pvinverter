"""Reproducible stress inputs and independent command invariants."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


@pytest.mark.parametrize("seed", range(12))
def test_matched_faults_and_invariants(seed):
    import stress_grid_return as lab

    c = lab.scenario(seed)
    assert lab.scenario(seed) == c
    assert lab.scenario(seed + 1) != c
    traces = []
    for strategy in lab.STRATEGIES:
        result = lab.trial(c, strategy)
        rows = result["rows"]
        assert result["violations"] == []
        assert result["commands"] == sum(r["command"] is not None for r in rows)
        assert result["grid_seconds"] == sum(r["source"] == "grid" for r in rows)
        assert result["grid_seconds"] > 30
        assert len(rows) == lab.SECONDS
        traces.append(
            [(r["loads"], r["available_w"], r["source"], r["fault"]) for r in rows]
        )
        if strategy == "adaptive":
            assert any(r["reserve_w"] for r in rows)
            assert all(r["reason"] for r in rows)
            assert result == lab.trial(c, strategy)
        for r in rows:
            if r["fault"] in ("offline", "restart"):
                assert r["command"] is None
            if r["forecast"]:
                assert r["command"] <= min(r["request"], r["cap"])
    assert all(trace == traces[0] for trace in traces)


def test_aggregate_preserves_seeds_and_extremes():
    import stress_grid_return as lab

    pairs = [lab.compare(i) for i in range(8)]
    summary = lab.summarize(pairs)
    assert summary["cases"] == 8 and summary["violations"] == 0
    for name in lab.STRATEGIES:
        stats = summary["strategies"][name]
        assert stats["max_peak_w"] == max(p[name]["peak_export_w"] for p in pairs)
        assert stats["max_peak_w"] == pairs[stats["worst_seed"]][name]["peak_export_w"]
    assert summary["worst_seeds"]
    assert summary["worst_seeds"] == lab.summarize(pairs)["worst_seeds"]


def test_monitor_rejects_unrequested_rises_and_unsafe_sources():
    import stress_grid_return as lab

    r = dict(
        command=4000,
        observed=1000,
        source="generator",
        evidence="valid",
        request=None,
        cap=None,
        forecast=None,
        state="generator-zero",
        pv_w=1000,
    )
    assert lab.violation(r)
    r.update(source="grid", request=4000, cap=2000)
    assert lab.violation(r)
    r.update(cap=4000, evidence="stale-meter")
    assert lab.violation(r)
    r.update(evidence="valid", state="grid-handoff")
    assert lab.violation(r) is None


def test_restart_and_charge_loss_do_not_spend_unobserved_charging_room():
    import stress_grid_return as lab

    p = lab.compare(391890, trace=True)
    assert p["case"]["fault"] == "restart"
    rows = p["adaptive"]["rows"]
    handoff = next(r for r in rows if r["state"] == "grid-handoff")
    assert handoff["battery_w"] < 0
    assert handoff["command"] <= sum(handoff["loads"]) - handoff["reserve_w"]
    assert p["adaptive"]["peak_export_w"] < p["baseline"]["peak_export_w"]
    assert all(
        r["response"]["up"]["count"] == 0 for r in rows if r["fault"] == "restart"
    )


def test_isolate_reserve_impact_without_accelerating():
    import stress_grid_return as lab

    p = lab.compare(394756, trace=True)
    assert p["reserve"]["prediction"]["scheduled"] == 0
    assert any(r["reserve_w"] for r in p["reserve"]["rows"])
    assert p["reserve"]["peak_export_w"] < p["adaptive"]["peak_export_w"]
    for r in p["reserve"]["rows"]:
        if r["command"] is not None and r["state"] != "grid-handoff":
            assert r["command"] - r["observed"] <= 600


def test_no_credit_for_unknown_or_invalid_charging_budget():
    import stress_grid_return as lab
    from dataclasses import replace

    c = lab.scenario(394756)
    for f in (
        "offline",
        "bms",
        "stale-meter",
        "stale-phase",
        "restart",
        "island",
        "generator",
    ):
        case = replace(c, fault=f, fault_start=25, duration=5)
        rows = lab.trial(case, "adaptive")["rows"]
        for r in rows[25:30]:
            assert r["reserve_w"] is None and r["forecast"] is None
            assert r["command"] in (0, None)
            assert not r["response"]["up"]["count"]


def test_monitor_checks_headroom_independently_of_planner_cap():
    import stress_grid_return as lab

    r = dict(
        command=8500,
        observed=1000,
        source="grid",
        evidence="valid",
        request=9000,
        cap=9000,
        forecast=None,
        state="grid-handoff",
        pv_w=1000,
        loads=(2000, 3000, 4000),
        battery_w=-1000,
        mppt_w=0,
        reserve_w=900,
        charge_w=3000,
        mppt_reserve_w=0,
    )
    assert lab.violation(r) == "reserve-exceeded"
    r.update(battery_w=1500, mppt_w=1500, mppt_reserve_w=1500)
    assert lab.violation(r) == "reserve-exceeded"
    r.update(battery_w=2500)
    assert lab.violation(r) is None


def test_replay_saved_extremes_and_exit_status(tmp_path):
    import subprocess

    script = Path(__file__).resolve().parents[1] / "tools" / "stress_grid_return.py"
    import json

    def run(*flags):
        return json.loads(
            subprocess.check_output([sys.executable, "-IS", str(script), *flags])
        )

    dest = tmp_path / "runs"
    summary = run("--cases", "3", "--save", str(dest))
    assert summary == json.loads((dest / "summary.json").read_text())
    seed = str(summary["worst_seeds"][0])
    assert run("--seed", seed, "--trace") == json.loads(
        (dest / (seed + ".json")).read_text()
    )
