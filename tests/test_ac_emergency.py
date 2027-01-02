"""No real controller, sockets or device settings. All time is virtual."""

from dataclasses import replace
import json
from pathlib import Path
import random
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from simulate_ac_emergency import (  # noqa: E402
    DEVICE_TIMERS,
    Emergency,
    FAULTS,
    RATING,
    SOURCES,
    frames,
    simulate,
    sweep,
)
from simulate_ac_coupling import Case, NOMINAL_WH, simulate as ideal  # noqa: E402


@pytest.mark.parametrize("rate", [0.5, 5])
@pytest.mark.parametrize("load", [0, 3000, 9000])
def test_two_samples_then_ac_delay_then_ramp_match_independent_model(rate, load):
    loads = (load / 3,) * 3
    r = simulate(Emergency(gradient=rate, loads_w=loads))
    reference = ideal(Case(mode="remote", delay_s=3, gradient=rate, loads_w=loads))
    assert r["first_cut_s"] == 1
    assert r["unabsorbed"]["seconds"] == pytest.approx(reference["unabsorbed_s"])
    assert r["unabsorbed"]["wh"] == pytest.approx(reference["unabsorbed_wh"])
    assert r["final_limit_w"] == load
    assert r["unmet"]["wh"] == 0


@pytest.mark.parametrize("source", SOURCES)
def test_no_meter_blocks_grid_only(source):
    r = simulate(Emergency(source=source, fault="meter", seconds=12), trace=True)
    assert all(not row["meter_available"] for row in r["trace"])
    if source == "grid":
        assert {row["state"] for row in r["trace"]} == {"meter-lost"}
        assert not r["commands"]
        assert r["grid_export"]["peak_w"] == pytest.approx(11000)
    else:
        assert r["commands"][0][:2] == (1, 3000)
        if source == "generator":
            assert r["commands"][1][:2] == (5, 0)


@pytest.mark.parametrize("fault", ["cerbo", "dongle", "cerbo-bms"])
@pytest.mark.parametrize("ttl", DEVICE_TIMERS)
@pytest.mark.parametrize("retained", [True, False])
def test_no_fictitious_readback_or_commands_during_outage(fault, ttl, retained):
    c = Emergency(
        fault=fault,
        initial_limit_w=9000,
        device_ttl=ttl,
        retained_limit=retained,
        seconds=ttl + 3,
    )
    r = simulate(c, trace=True)
    assert not r["commands"]
    assert r["first_release_observed_s"] is None
    assert all(row["observed_limit_w"] is None for row in r["trace"])
    assert r["device_expired_s"] == (None if retained else ttl - 1)
    assert r["final_limit_w"] == (9000 if retained else RATING)
    assert ("expiry-without-grid" in r["warnings"]) is not retained


@pytest.mark.parametrize("fault", ["cerbo", "dongle", "cerbo-bms"])
def test_expiring_during_outage_can_reintroduce_surplus(fault):
    c = Emergency(gradient=5, device_ttl=10, fault=fault, fault_at=16)
    r = simulate(c)
    assert r["commands"][-1] == (11, 3000, "renew")
    assert r["surplus_onset_after_balance_s"] == r["device_expired_s"] == 21
    assert r["unabsorbed"]["end_w"] == pytest.approx(11000)
    held = simulate(replace(c, retained_limit=True))
    assert held["unabsorbed"]["end_w"] == 0
    assert held["surplus_onset_after_balance_s"] is None


@pytest.mark.parametrize("fault", ["dongle", "cerbo", "cerbo-bms"])
def test_reconnect_exposes_original_supervisor_release_before_new_cut(fault):
    c = Emergency(gradient=5, fault=fault, fault_at=16, restore_s=25, seconds=40)
    r = simulate(c)
    assert all(t < 16 or t >= 25 for t, _, _ in r["commands"])
    assert (26, 30000, "restore") in r["commands"]
    assert r["first_release_observed_s"] == 27
    assert "release-without-grid" in r["warnings"]
    assert r["surplus_onset_after_balance_s"] == 28
    assert r["final_limit_w"] == 3000


def test_missing_bms_does_not_create_a_new_ess_request():
    r = simulate(Emergency(fault="bms", fault_at=16, gradient=5), trace=True)
    assert all(row["request_w"] is None for row in r["trace"] if row["t"] >= 16)
    assert (72, 30000, "fallback") in r["commands"]
    assert "release-without-grid" in r["warnings"]
    assert r["device_expired_s"] is None


@pytest.mark.parametrize("derating", ("none", "initial", "rated"))
@pytest.mark.parametrize("trip", (None, 0, 0.1, 0.137))
def test_independent_frequency_response_and_trip(derating, trip):
    c = Emergency(fault="cerbo", derating=derating, trip_delay_s=trip, seconds=10)
    r = simulate(c)
    ref = ideal(
        Case(
            mode="frequency",
            loads_w=c.loads_w,
            derating=derating,
            trip_delay_s=trip,
            seconds=c.seconds,
        )
    )
    assert r["unabsorbed"]["wh"] == pytest.approx(ref["unabsorbed_wh"])
    if trip is None:
        assert r["first_trip_s"] is None
        assert r["unabsorbed"]["end_w"] == pytest.approx(
            3720 if derating == "initial" else 11000
        )
    else:
        assert r["first_trip_s"] == pytest.approx(1.5 + trip)
        assert r["unabsorbed"]["seconds"] == pytest.approx(1.5 + trip)
        assert r["battery_discharge_wh"] > 0
        assert r["unmet"]["wh"] == 0


def test_simultaneous_loss_leaves_load_unserved_after_trip():
    c = Emergency(
        fault="cerbo-bms", trip_delay_s=0.1, soc_pct=50, ccl_a=200, mppt_w=4000
    )
    r = simulate(c)
    assert r["unmet"]["wh"] == pytest.approx((120 - 1.6) * 3000 / 3600)
    assert r["final_soc"] == 50
    assert r["battery_charge_wh"] == r["battery_discharge_wh"] == 0


@pytest.mark.parametrize("transfer,tripped", [(1, False), (2, True), (5, True)])
def test_generator_transfer_cancels_unfinished_sweep_but_never_revives_trip(
    transfer, tripped
):
    c = Emergency(
        source="generator",
        fault="cerbo",
        generator_s=transfer,
        trip_delay_s=0.1,
        seconds=12,
    )
    r = simulate(c, trace=True)
    assert (r["first_trip_s"] is not None) == tripped
    assert (r["generator_reverse"]["wh"] == 0) == tripped
    for row in r["trace"]:
        if row["t"] >= transfer:
            assert row["frequency_hz"] is None
            assert row["source"] == "generator"
            assert row["unmet_w"] == row["unabsorbed_w"] == 0


def test_reverse_on_one_generator_phase_despite_net_import():
    c = Emergency(
        source="generator",
        generator_s=0,
        loads_w=(100, 5000, 12000),
        fault="cerbo",
        seconds=3,
    )
    r = simulate(c, trace=True)
    assert all(row["generator_net_w"] > 0 for row in r["trace"])
    assert r["generator_reverse"]["peak_w"] == pytest.approx(14000 / 3 - 100)
    assert "generator_reverse" in r["warnings"]


@pytest.mark.parametrize("source", ("island", "generator"))
def test_upstream_solar_separated_on_grid_loss(source):
    r = simulate(Emergency(source=source, position=2), trace=True)
    assert all(row["pv_w"] == 0 and not row["pv_on_bus"] for row in r["trace"])
    assert not r["commands"]
    assert r["unabsorbed"]["wh"] == r["generator_reverse"]["wh"] == 0
    assert "expiry-without-grid" not in r["warnings"]
    assert r["battery_discharge_wh"] > 0


def test_imbalanced_island_does_not_cancel_phase_residuals():
    r = simulate(Emergency(loads_w=(0, 0, 14000), fault="cerbo-bms", seconds=1))
    assert r["unabsorbed"]["peak_w"] == pytest.approx(28000 / 3)
    assert r["unmet"]["peak_w"] == pytest.approx(28000 / 3)
    assert r["above_phase"]["peak_w"] == pytest.approx(28000 / 3 - 8000)


@pytest.mark.parametrize("soc", [20, 20.00001, 85, 99.99999, 100])
@pytest.mark.parametrize("priority", ("mppt", "ac"))
def test_seeded_phase_dc_energy_balance(soc, priority):
    rng = random.Random(390)
    for _ in range(25):
        c = Emergency(
            source=rng.choice(SOURCES),
            fault=rng.choice([k for k in FAULTS if k not in ("none", "meter-stale")]),
            fault_at=1,
            restore_s=4,
            seconds=6,
            generator_s=3,
            loads_w=tuple(rng.randrange(16000) for _ in range(3)),
            pv_w=rng.randrange(14001),
            ccl_a=rng.randrange(321),
            dcl_a=rng.randrange(321),
            mppt_w=rng.randrange(8000),
            soc_pct=soc,
            priority=priority,
        )
        energy = 0
        for r in frames(c):
            assert 20 - 1e-8 <= r["soc"] <= 100 + 1e-8
            assert -51 * c.dcl_a - 1e-6 <= r["battery_w"] <= 51 * c.ccl_a + 1e-6
            assert 0 <= r["mppt_w"] <= c.mppt_w
            if not r["bms_connected"]:
                assert r["battery_w"] == r["mppt_w"] == 0
            assert sum(r["phase_residual_w"]) + r["pv_w"] + r[
                "mppt_w"
            ] == pytest.approx(sum(c.loads_w) + r["battery_w"] + r["loss_w"], abs=1e-5)
            energy += r["battery_w"] * r["dt"]
            assert (r["soc"] - soc) * NOMINAL_WH * 36 == pytest.approx(energy, abs=1e-5)


@pytest.mark.parametrize(
    "options",
    [
        dict(fault="bogus"),
        dict(source="bogus"),
        dict(seconds=True),
        dict(position=0),
        dict(pv_w=14001),
        dict(initial_limit_w=-1),
        dict(loads_w=(0, 0)),
        dict(loads_w=(1, float("nan"), 2)),
        dict(soc_pct=19),
        dict(ccl_a=-1),
        dict(dcl_a=float("inf")),
        dict(mppt_w=True),
        dict(priority="none"),
        dict(delay_s=0.5),
        dict(device_ttl=5),
        dict(retained_limit=1),
        dict(derating="bad"),
        dict(source="grid", trip_delay_s=1),
        dict(position=2, derating="rated"),
        dict(fault_at=2),
        dict(fault="dongle", fault_at=5, restore_s=5),
        dict(source="generator", generator_s=120),
        dict(trip_delay_s=-0.1),
    ],
)
def test_reject_invalid_inputs(options):
    with pytest.raises(ValueError):
        Emergency(**options)


def test_cli_and_sweep_agree_without_network_or_packages():
    result = subprocess.check_output(
        [
            sys.executable,
            "-IS",
            str(TOOLS / "simulate_ac_emergency.py"),
            "--seconds",
            "8",
            "--sweep",
        ],
        text=True,
    )
    assert len(json.loads(result)) == 19
    assert json.loads(result) == json.loads(
        json.dumps(list(sweep(Emergency(seconds=8))))
    )


def test_frozen_meter_never_refreshes_lease_and_needs_fresh_pair_after_timeout():
    c = Emergency(
        source="grid", fault="meter-stale", fault_at=4, restore_s=20, seconds=24
    )
    ticks = {r["t"]: r for r in frames(c) if r["t"] % 1 == 0}
    assert ticks[3]["request_w"] == 3000
    assert ticks[4]["meter_state"] == "active" and not ticks[4]["meter_available"]
    assert all(ticks[i]["request_w"] is None for i in range(4, 21))
    assert ticks[16]["meter_state"] == "meter-timeout"
    assert ticks[20]["state"] == "recovering"
    assert ticks[21]["request_w"] == 3000


@pytest.mark.parametrize("fault", ["cerbo", "dongle"])
def test_observation_after_expiry_distinct_from_physical_expiry(fault):
    r = simulate(
        Emergency(
            fault=fault, initial_limit_w=9000, device_ttl=10, restore_s=25, seconds=40
        )
    )
    assert r["device_expired_s"] == 9
    assert r["first_release_observed_s"] == 25
    assert r["final_limit_w"] == 3000


def test_generator_no_remote_response_with_stale_cerbo_and_hidden_timer_expiry():
    c = Emergency(
        source="generator",
        generator_s=5,
        fault="cerbo",
        fault_at=16,
        device_ttl=10,
        gradient=5,
    )
    r = simulate(c, trace=True)
    assert r["device_expired_s"] == 25
    assert r["commands"][-1][:2] == (15, 0)
    assert r["generator_reverse"]["end_w"] == pytest.approx(11000)
    assert simulate(replace(c, retained_limit=True))["generator_reverse"]["end_w"] == 0


@pytest.mark.parametrize("fault", ["none", "bms", "meter"])
def test_generator_zero_request_survives_bms_or_meter_fault(fault):
    c = Emergency(source="generator", fault=fault, seconds=15)
    r = simulate(c)
    assert (5, 0, "tighten") in r["commands"]
    assert r["generator_reverse"]["seconds"] == 10


@pytest.mark.parametrize("position", [1, 2])
def test_sweep_switches_only_the_requested_topology(position):
    rows = list(
        sweep(
            Emergency(
                position=position,
                seconds=8,
                derating="initial" if position == 1 else "none",
            )
        )
    )
    for row in rows:
        c = row["case"]
        assert c["position"] == position
        if c["source"] == "grid" or position == 2:
            assert c["derating"] == "none"
        else:
            assert c["derating"] == "initial"
