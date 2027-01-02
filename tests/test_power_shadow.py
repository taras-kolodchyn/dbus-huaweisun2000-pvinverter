import csv
import io
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from dbus_huaweisun2000_pvinverter.power_shadow import PowerShadow  # noqa: E402


def pv(watts=12000):
    return {
        "/Ac/Power": watts,
        "/Ac/MaxPower": 30000,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
    }


def meter(stamp, powers=(1000, 0, -1000)):
    return {
        "State": "online",
        "Type": 1,
        "Power": sum(powers),
        "L1/Power": powers[0],
        "L2/Power": powers[1],
        "L3/Power": powers[2],
        "LastUpdateTimestamp": stamp,
    }


def test_hold_only_releases_after_sustained_headroom_on_real_samples():
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    for t in (105, 110, 115, 120, 125, 130):
        row = model.update(pv(), t, meter(t, (0, 0, 0)), t)
        assert row["PerPhase/Target"] == 12000
        assert row["PerPhase/Limit"] == 9000
        assert row["Total/Limit"] == 12000
        assert row["PerPhase/Reason"] == "hold"
    assert (
        model.update(pv(), 135, meter(135, (0, 0, 0)), 135)["PerPhase/Limit"] == 12000
    )


def test_export_from_other_sources_cannot_require_more_than_all_huawei_pv():
    row = PowerShadow().update(pv(1000), 100, meter(100, (0, 2000, 0)), 100)
    assert row["LimitingPhase"] == 2
    assert row["Total/RequiredReduction"] == 2000
    assert row["PerPhase/RequiredReduction"] == 6000
    assert row["PerPhase/Limit"] == row["Total/Limit"] == 0
    assert row["PerPhase/Reduction"] == 1000


def test_high_import_is_capped_and_does_not_predict_increased_generation():
    row = PowerShadow().update(pv(29500), 100, meter(100, (-500, -500, -500)), 100)
    assert row["Total/Limit"] == row["PerPhase/Limit"] == 30000
    assert row["PerPhase/Reduction"] == row["Total/RampFastSeconds"] == 0


@pytest.mark.parametrize(
    "power,reading,reason",
    [
        ({"/Ac/Power": 0}, {}, "idle"),
        ({"/Ac/Power": -1}, {}, "invalid-power"),
        ({"/Dc/Power": -(2**31)}, {}, "invalid-power"),
        ({"/Ac/MaxPower": 0}, {}, "invalid-power"),
        ({"/Ac/Power": float("nan")}, {}, "invalid-power"),
        ({"/Ac/NumberOfPhases": 1}, {}, "unsupported-topology"),
        ({"/Diagnostics/DeviceStatus": None}, {}, "inverter-unavailable"),
        ({"/Diagnostics/DeviceStatus": 768}, {}, "inverter-unavailable"),
        ({}, {"Type": 0}, "unsupported-topology"),
        ({}, {"State": "partial"}, "partial"),
        ({}, {"L1/Power": None}, "invalid-meter"),
        ({}, {"L2/Power": float("inf")}, "invalid-meter"),
        ({}, {"L3/Power": True}, "invalid-meter"),
        ({}, {"Power": 4000}, "meter-mismatch"),
        ({}, {"LastUpdateTimestamp": 106}, "stale"),
        ({}, {"LastUpdateTimestamp": 100}, "stale"),
    ],
)
def test_bad_pair_drops_old_limits_and_resets_the_hold(power, reading, reason):
    model = PowerShadow()
    assert model.update(pv(), 100, meter(100), 100)["State"] == "active"
    row = model.update({**pv(), **power}, 105, {**meter(105), **reading}, 105)
    assert row["State"] == reason
    assert row["Total/Limit"] is row["PerPhase/Reduction"] is None
    assert (
        model.update(pv(), 110, meter(110, (0, 0, 0)), 110)["PerPhase/Limit"] == 12000
    )


def test_slow_poll_and_expired_cached_samples_invalidate_limits():
    model = PowerShadow()
    assert model.update(pv(), 96, meter(100), 100)["State"] == "stale"
    model.update(pv(), 100, meter(100), 100)
    assert model.update(pv(), 105, None, 105) is None
    assert model.update(pv(), 113, None, 113)["State"] == "stale"
    assert model.update(pv(), 115, None, 115) is None


def test_replay_meter_only_never_borrows_a_previous_pv_reading():
    samples = (
        "timestamp,pv_w,max_w,device_status,grid_w,l1_w,l2_w,l3_w\n"
        "100,12000,30000,512,0,-1000,0,1000\n"
        "105,,,,-700,200,-800,-100\n"
        "110,12000,30000,512,0,0,0,0\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(ROOT / "tools/replay_shadow.py")],
        input=samples,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    first, partial, last = csv.DictReader(io.StringIO(result.stdout))
    assert first["PerPhase/Limit"] == "9000"
    assert partial["State"] == "meter-only"
    assert float(partial["Total/RequiredReduction"]) == 700
    assert float(partial["PerPhase/RequiredReduction"]) == 2400
    assert partial["Total/Limit"] == partial["PerPhase/RampSlowSeconds"] == ""
    assert last["PerPhase/Limit"] == "12000"


def test_capture_skips_duplicates_and_replays_the_exact_pair(monkeypatch):
    import capture_shadow
    from replay_shadow import HEADER, replay

    model = PowerShadow()
    first = model.update(pv(), 100, meter(100), 100)
    second = model.update(pv(11000), 105, meter(105, (-500, -500, 0)), 105)
    snapshots = iter([first, first, second])
    monkeypatch.setattr(capture_shadow.time, "time", lambda: 105)
    monkeypatch.setattr(capture_shadow.time, "sleep", lambda _: None)
    contents = io.StringIO()
    csv.writer(contents).writerows(capture_shadow.samples(snapshots.__next__, 2))
    assert contents.getvalue().splitlines()[0] == HEADER
    contents.seek(0)
    recovered = list(replay(contents))
    assert recovered == [
        {"timestamp": str(r["LastUpdateTimestamp"]), **r} for r in (first, second)
    ]


@pytest.mark.parametrize(
    "state,stamp", [("idle", 100), ("active", 87), ("active", 101)]
)
def test_capture_rejects_inactive_and_expired_estimates(monkeypatch, state, stamp):
    import capture_shadow

    row = PowerShadow().update(pv(), stamp, meter(stamp), stamp)
    row["State"] = state
    monkeypatch.setattr(capture_shadow.time, "time", lambda: 100)
    with pytest.raises(ValueError):
        list(capture_shadow.samples(lambda: row, 1))


@pytest.mark.parametrize(
    "record",
    [
        "100,,30000,512,10,10,0,0",
        "100,12000,30000,512,10,10,0",
        "100,12000,30000,512,0,0,0,0\n100,,,,0,0,0,0",
    ],
)
def test_replay_identifies_malformed_or_out_of_order_samples(record):
    from replay_shadow import HEADER, replay

    with pytest.raises(ValueError, match="line [23]"):
        list(replay(io.StringIO(HEADER + "\n" + record)))


@pytest.mark.parametrize(
    ("flag", "key"), [("--shadow-mode", "ShadowMode"), ("--power-probe", "PowerProbe")]
)
def test_configure_shadow_changes_only_local_setting(tmp_path, flag, key):
    script = tmp_path / "dbus"
    script.write_text(
        '#!/bin/sh\nif [ "$4" = SetValue ]; then echo "$*" >> "$LOG"; fi\necho 1\n'
    )
    script.chmod(0o700)
    log = tmp_path / "log"
    env = dict(os.environ, PATH=str(tmp_path), LOG=str(log))
    for mode, expected in (("1", 0), ("0", 0), ("2", 1)):
        proc = subprocess.run(
            ["/bin/sh", str(ROOT / "configure.sh"), flag, mode],
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode == expected, proc.stderr
    assert log.read_text().splitlines() == [
        f"-y com.victronenergy.settings /Settings/HuaweiSUN2000/{key} SetValue 1",
        f"-y com.victronenergy.settings /Settings/HuaweiSUN2000/{key} SetValue 0",
    ]


def test_shadow_bounds_include_rated_output_and_expire_after_twelve_seconds():
    from dbus_huaweisun2000_pvinverter.power_shadow import pv_problem

    assert pv_problem(None, 1, 1) == "inverter-offline"
    assert pv_problem(pv(30000), 100, 112) is None
    assert pv_problem(pv(30001), 100, 112) == "invalid-power"
    assert pv_problem(pv(), 100, 112.01) == "stale"
    assert pv_problem(pv(), 0, 1) == "stale"
    assert pv_problem({**pv(1), "/Ac/MaxPower": 1}, 1, 1) is None
    assert pv_problem({**pv(0), "/Ac/MaxPower": 0}, 1, 1) == "invalid-power"
    assert pv_problem({**pv(1), "/Ac/MaxPower": 1.5}, 1, 1) == "invalid-power"


@pytest.mark.parametrize("total,delta", [(100, 5), (1000, 10)])
def test_phase_mismatch_tolerance_and_direction(total, delta):
    from dbus_huaweisun2000_pvinverter.power_shadow import meter_only

    assert meter_only({"State": "offline"})["State"] == "offline"
    sample = meter(100, (total, 0, 0))
    sample["Power"] += delta
    row = meter_only(sample)
    assert row["State"] == "meter-only"
    assert row["GridPower"] == -(total + delta)
    sample["Power"] += 1
    assert meter_only(sample)["State"] == "meter-mismatch"
    assert meter_only(meter(100, (-300, 0, 50)))["GridPower"] == 250


@pytest.mark.parametrize("total", [None, True, "0", float("nan"), 2**31 - 1])
def test_invalid_total_clears_both_estimates_even_with_valid_phases(total):
    model = PowerShadow()
    assert model.update(pv(), 100, meter(100), 100)["State"] == "active"
    bad = dict(meter(105), Power=total)
    row = model.update(pv(), 105, bad, 105)
    assert row["State"] == "invalid-meter"
    assert row["PerPhase/Limit"] is row["Total/Limit"] is None


@pytest.mark.parametrize("bad", [True, 1e308, float("nan"), 10**420])
def test_bad_timestamp_invalidates_estimates_without_overflow(bad):
    reading = meter(bad)
    row = PowerShadow().update(pv(), 100, reading, 100)
    assert row["State"] == "stale" and row["Total/Limit"] is None


def test_dynamic_row_values_cannot_become_unvalidated_status_strings():
    sample = meter(100)
    sample["State"] = [1, 2]
    row = PowerShadow().update(pv(), 100, sample, 100)
    assert row["State"] == "meter-unavailable"


@pytest.mark.parametrize(
    "invalid",
    ["L1/GridPower", "L2/GridPower", "L3/GridPower", "GridPower", "Generation"],
)
def test_grid_pair_owns_validated_values_and_clock_offset(invalid):
    from dbus_huaweisun2000_pvinverter.samples import GridPair

    row = PowerShadow().update(pv(), 100, meter(101), 101)
    reading = GridPair.parse(row)
    assert reading.offset == 1 and reading.timestamp == 101
    assert reading.phases_w == (-1000, 0, 1000)
    assert GridPair.parse(dict(row, **{invalid: True})) == "invalid-meter"
    for key in ("MeterTimestamp", "PvStartTimestamp"):
        assert GridPair.parse(dict(row, **{key: None})) == "stale"
    assert GridPair.parse({"State": "offline"}) == "offline"
    row.pop("MeterTimestamp")
    row.pop("PvStartTimestamp")
    assert GridPair.parse(row).offset == 0


@pytest.mark.parametrize("stamp", [None, 0, -1])
def test_meter_only_requires_timestamp(stamp):
    from dbus_huaweisun2000_pvinverter.power_shadow import meter_only

    assert meter_only(meter(stamp))["State"] == "stale"


def test_skew_boundary_keeps_original_timestamps_and_both_ramp_units():
    row = PowerShadow().update(pv(), 100, meter(103), 103)
    assert row["State"] == "active"
    assert row["PvStartTimestamp"] == 100 and row["MeterTimestamp"] == 103
    assert row["PerPhase/RampSlowSeconds"] == 20
    assert row["PerPhase/RampFastSeconds"] == 2
    assert row["PerPhase/Reduction"] == 3000


@pytest.mark.parametrize(
    "start,stamp,issue",
    [(101, 100, "meter-not-advanced"), (100, 101, "pv-not-advanced")],
)
def test_repeated_stamp_on_only_one_side_of_pair(start, stamp, issue):
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    assert model.update(pv(), start, meter(stamp), 101)["PairIssue"] == issue


def test_rating_change_restarts_both_holds_without_using_the_old_ceiling():
    model = PowerShadow()
    model.update(pv(), 100, meter(100), 100)
    sample = {**pv(), "/Ac/MaxPower": 15000}
    row = model.update(sample, 105, meter(105, (-3000, -3000, -3000)), 105)
    assert row["PerPhase/Limit"] == row["Total/Limit"] == 15000


def test_signed_low_sentinel_is_invalid_even_for_matching_phases():
    from dbus_huaweisun2000_pvinverter.power_shadow import meter_only

    assert meter_only(meter(100, (-2147483648, 0, 0)))["State"] == "invalid-meter"


def test_typed_huawei_measurements_freeze_phase_signs_and_units():
    from dataclasses import FrozenInstanceError
    from dbus_huaweisun2000_pvinverter.samples import InverterSnapshot, MeterSnapshot

    raw_pv, raw_meter = pv(), meter(220, (50, -200, 50))
    inverter = InverterSnapshot.parse(raw_pv, 219)
    grid = MeterSnapshot.parse(raw_meter)
    raw_meter["Power"] = 1500
    raw_pv["/Ac/Power"] = 120
    assert inverter.generation_w == 12000 and inverter.started == 219
    assert grid.grid_w == 100 and grid.phases_w == (-50, 200, -50)
    with pytest.raises(FrozenInstanceError):
        grid.grid_w = 50


@pytest.mark.parametrize(
    "soc,bms,ve,solar,expected",
    [
        (100, 80, 100, 1000, 0),
        (90, 80, 100, 1000, 3000),
        (90, 80, 20, 1000, 1000),
        (90, 80, 100, 5000, 0),
    ],
)
def test_battery_snapshot_subtracts_dc_solar_once(soc, bms, ve, solar, expected):
    from dbus_huaweisun2000_pvinverter.samples import BatterySnapshot

    limits = BatterySnapshot(soc, 50, bms, ve, solar)
    assert limits.bms_w == 4000
    assert limits.remaining() == expected


def test_valid_dc_measurement_preserves_the_ac_generation():
    model = PowerShadow()
    row = model.update({**pv(), "/Dc/Power": 0}, 105, meter(105), 105)
    assert row["State"] == "active" and row["Generation"] == pv()["/Ac/Power"]
