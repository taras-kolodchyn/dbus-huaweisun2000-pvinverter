"""Cross-check source protection on the offline limit interface and plant."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from compare_ess_timers import compare  # noqa: E402
from ess_source_recovery import SourceRecovery  # noqa: E402
from ess_watchdog import Recovery  # noqa: E402
from simulate_ac_emergency import Emergency, simulate  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, Supply, DIAG, LIMIT  # noqa: E402


def grid(t, cap=8950):
    return Supply(t, 1, 1, True, grid_w=cap)


def model():
    m = PowerLimitModel(source_policy=True, device_ttl=90)
    assert not m.request(9000)
    m.step(supply=grid(0))
    return m


@pytest.mark.parametrize(
    "supply",
    [
        None,
        grid(0),
        grid(1, -1),
        grid(1, True),
        grid(1, 30001),
        Supply(1, 1, 0, True),
        Supply(1, 1, 1, False),
        Supply(1, True, 1, True),
        Supply(1, 240, 240, True),
        Supply(1, 2, 0, True),
    ],
)
def test_new_topology_overrides_even_an_accepted_full_release(supply):
    m = model()
    assert m.request(30000.0)
    m.step(supply=supply)
    assert m.paths[DIAG + "CommandWatts"] == 0
    assert m.paths[LIMIT] == 30000
    assert not m.request(30000)


@pytest.mark.parametrize(
    "bad", [-1, 30001, None, float("nan"), float("inf"), "5", True]
)
def test_invalid_requests_do_not_displace_the_tightest_cap(bad):
    m = model()
    assert m.request(3000.75) and m.request(8000)
    assert not m.request(bad)
    m.step(supply=grid(1))
    assert m.paths[DIAG + "CommandWatts"] == 3000


@pytest.mark.parametrize("cap", [5950, 8950])
def test_sparse_real_controller_cadence_with_independent_grid_bound(cap):
    m = model()
    m.step(supply=Supply(1, 2, 0, True))
    for t in range(2, 15):
        if t in (3, 8, 13):
            assert m.request(14000.0)
        m.step(supply=grid(t, cap))
        if t < 13:
            assert m.paths[LIMIT] == 0 and not m.paths[DIAG + "CommandWatts"]
        if t == 13:
            assert m.paths[DIAG + "State"] == "grid-handoff"
            assert m.paths[DIAG + "CommandWatts"] == cap
    assert m.paths[LIMIT] == cap


def test_stale_call_does_not_count_after_long_gap_or_reboot():
    m = model()
    m.step(supply=Supply(1, 240, 240, True, 3200))
    assert m.paths[DIAG + "CommandWatts"] == 3200
    m.step(reboot=True, supply=grid(2))
    assert not m.request(30000)
    m.step(supply=grid(3))
    assert m.paths[DIAG + "State"] == "checking"
    m.step(supply=grid(4))
    for t in range(5, 24):
        if t in (5, 10, 17, 22, 23):
            assert m.request(12000)
        m.step(supply=grid(t))
        if t < 23:
            assert m.paths[DIAG + "CommandWatts"] in (None, 3200)
    assert m.paths[DIAG + "CommandWatts"] == 8950


def test_refusal_preserves_conflict_even_after_restart():
    m = model()
    assert m.request(4000)
    m.step(supply=grid(1), refuse=True)
    for t in range(2, 9):
        m.step(supply=grid(t), reboot=t == 5)
        assert m.paths[DIAG + "CommandWatts"] is None
    assert m.paths[DIAG + "State"] == "conflict"


def test_persistent_is_not_an_expiring_lease_with_synthetic_renewals():
    r = simulate(Emergency(policy="source", device_ttl=0, seconds=300))
    assert r["commands"] == [(1, 3000, "island-hold")]
    assert r["device_expired_s"] is None
    assert r["final_limit_w"] == 3000
    r = simulate(Emergency(policy="source", source="grid", fault="meter", device_ttl=0))
    assert r["commands"] == [(56, 30000, "fallback")]


def test_persistent_reconnect_keeps_the_bound_and_rejects_spurious_expiry():
    s = SourceRecovery("lab", 30000, 0)
    s.tick(0, 3000, 30000, source="grid")
    for t in (11, 12, 13):
        p = s.tick(t, 9000, 3000, source="island")
        assert p.command_watts is None and p.state != "conflict"
    assert s.tick(14, 9000, 30000, source="island").state == "conflict"


def test_zero_timer_is_opt_in_and_never_allowed_for_the_daylight_trial():
    with pytest.raises(ValueError):
        Emergency(device_ttl=0)
    with pytest.raises(ValueError):
        Emergency(policy="source", device_ttl=0, retained_limit=True)
    with pytest.raises(ValueError):
        Recovery.checkpoint("lab", 30000, 900, 0, 0, trial=True, allow_zero=True)


def test_timer_screen_does_not_treat_expiry_as_observed_or_universal():
    result = compare()["sources"]
    assert sum(len(r["cases"]) for s in result.values() for r in s["rows"]) == 121
    assert not result["grid"]["screened"]
    assert [a["timer_s"] for a in result["island"]["screened"]] == [0]
    for source in result.values():
        assert len(source["rows"]) == 11
        for row in source["rows"]:
            lost = row["cases"][1]
            assert lost["observed_release_s"] is None
            if row["behavior"] != "expires":
                assert lost["expiry_s"] is None
    grid_lost = result["grid"]["rows"][0]["cases"][1]
    assert grid_lost["physical_release_s"] == 21
    assert grid_lost["release_deadline_s"] == 75
    assert result["island"]["rows"][-1]["cases"][-1][
        "extra_discharge_wh"
    ] == pytest.approx(78.9474)
