"""Exercise rolling windows and model the same PV trace with two dispatch policies."""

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
