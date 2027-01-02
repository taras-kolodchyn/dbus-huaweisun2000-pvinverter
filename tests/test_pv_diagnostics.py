"""Independent measurements in V and A. No Modbus or device dependencies."""

from datetime import UTC, datetime, timedelta, timezone
import json

import pytest


def module():
    from dbus_huaweisun2000_pvinverter import pv_diagnostics

    return pv_diagnostics


GROUP = {"inputs": [1, 2, 4], "wp": [1000, 2000, 1000], "window": [570, 900]}
PROFILE = {"groups": [GROUP], "alarms": True}
NOON = datetime(2026, 2, 1, 12, tzinfo=UTC).timestamp()
KEY = "Strings/1/"


def monitor(path=None, **kwargs):
    return module().Monitor(PROFILE, source="A", zone=UTC, path=path, **kwargs)


def reading(t, amps=1, sun=1, status=512, temp=44, resistance=5, alerts=None):
    return module().Sample(
        t,
        status,
        [(500, amps), (500, 2 * sun), (450, 0), (500, sun)],
        96.5,
        temp,
        resistance,
        alerts,
    )


def daylight(m, *, t=0, end=360, **kwargs):
    for i in range(0, end + 1, 10):
        row = m.update(reading(t + i, **kwargs), NOON + t + i)
    return row


def test_equal_specific_yield_and_excluded_inputs():
    row = daylight(monitor())
    assert row[KEY + "Voltage"] == 500
    assert row["Strings/2/Power"] == 1000
    assert row["Strings/2/Current"] == 2
    assert row[KEY + "Ratio"] == 1
    assert row[KEY + "State"] == "normal"
    assert row["Strings/3/State"] == "unassigned"
    assert row[KEY + "LostKWhToday"] == 0


def test_confirmed_zero_and_persistent_deficit_have_separate_states():
    row = daylight(monitor(), amps=0)
    assert row[KEY + "State"] == "possible-disconnect"
    assert row[KEY + "LostKWhToday"] == pytest.approx(0.008333, abs=1e-6)
    assert row["Strings/2/State"] != "possible-disconnect"
    row = daylight(monitor(), amps=0.5)
    assert row[KEY + "State"] == "underperforming"
    assert row[KEY + "LostKWhToday"] == pytest.approx(0.004167, abs=1e-6)


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(status=513),
        dict(status=None),
        dict(status=514),
        dict(amps=None),
        dict(amps=-1),
        dict(sun=0.05),
    ],
)
def test_curtailment_darkness_and_bad_measurements_cannot_accrue_loss(kwargs):
    row = daylight(monitor(), **{"amps": 0, **kwargs})
    assert row[KEY + "LostKWhToday"] == 0
    assert row[KEY + "State"] in {"excluded", "missing"}


def test_shadow_window_unstable_peers_stale_data_and_gaps_break_confirmation():
    m = monitor()
    assert daylight(m, t=-4 * 3600, amps=0)[KEY + "State"] == "excluded"
    daylight(m, amps=0, end=280)
    for t in range(290, 710, 10):
        row = m.update(reading(t, 0, 0.4 if t % 20 else 1), NOON + t)
    assert row[KEY + "LostKWhToday"] == 0
    assert daylight(m, t=800, amps=0, end=250)[KEY + "State"] == "pending"
    stale = m.update(reading(1050, 0), NOON + 1400)
    assert stale[KEY + "LostKWhToday"] == 0
    assert m.update(None, NOON + 1410)[KEY + "Power"] is None
    assert m.update(reading(1500, 0), NOON + 1500)[KEY + "State"] == "pending"


def test_relative_decline_and_insulation_trend_require_three_qualified_days(tmp_path):
    p = tmp_path / "log.json"
    for i, ratio in enumerate((1, 0.93, 0.86)):
        m = monitor(p)
        row = daylight(m, t=i * 86400, amps=ratio, resistance=5 - i, end=960)
    assert row[KEY + "Declining"] == 1
    assert row["Health/InsulationDeclining"] == 1
    assert row[KEY + "State"] == "normal"
    later = daylight(m, t=4 * 86400, amps=0.8, end=960)
    assert later[KEY + "Declining"] == 0


def test_local_day_and_persistence_do_not_cross_inverters(tmp_path):
    p = tmp_path / "history.json"
    zone = timezone(timedelta(hours=2))

    def start(source):
        return module().Monitor(PROFILE, zone=zone, source=source, path=p)

    m = start("one")
    row = m.update(reading(1, temp=60), NOON + 35999)
    assert row["Health/TemperatureMaxToday"] == 60
    assert (
        start("one").update(reading(2, temp=45), NOON + 35999.5)[
            "Health/TemperatureMaxToday"
        ]
        == 60
    )
    assert (
        start("one").update(reading(3, temp=41), NOON + 36000)[
            "Health/TemperatureMaxToday"
        ]
        == 41
    )
    assert (
        start("other").update(reading(4, temp=25), NOON + 36001)[
            "Health/TemperatureMaxToday"
        ]
        == 25
    )
    p.write_text("{broken")
    assert start("one").update(reading(5), NOON + 36002)["Health/Temperature"] == 44


def test_alarm_transitions_ignore_unknown_samples_preserve_history_and_localize(
    tmp_path,
):
    p = tmp_path / "journal.json"
    m = monitor(p)
    data = module().Alerts((128, 4, 64), 2062, 1)
    row = m.update(reading(1, alerts=data), NOON)
    assert row["Health/FaultCode"] == 2062
    assert row["Health/ActiveCodes"] == "2032,2062,2015"
    assert "insulation" in row["Health/Message"].lower()
    m = monitor(p, language="uk-UA")
    assert m.update(None, NOON + 1)["Health/ActiveCodes"] is None
    row = m.update(reading(3, alerts=data), NOON + 2)
    assert "ізоляц" in row["Health/Message"].lower()
    assert len(json.loads(row["Health/History"])) == 3
    data = module().Alerts((0, 0, 0), 0, 4)
    row = m.update(reading(4, alerts=data), NOON + 3)
    assert row["Health/ActiveCodes"] == ""
    history = json.loads(row["Health/History"])
    assert len(history) == 6
    assert history[-1][2] is False


@pytest.mark.parametrize(
    "group",
    [
        dict(GROUP, inputs=[1, 2, 1]),
        dict(GROUP, inputs=[0, 1, 2]),
        dict(GROUP, wp=[1, 0, 500]),
        dict(GROUP, wp=[1, 2]),
        dict(GROUP, window=[800, 700]),
        dict(GROUP, window=[0, 1500]),
        dict(GROUP, wp=[True, 500, 500]),
        dict(GROUP, wp=[float("nan"), 500, 500]),
    ],
)
def test_ambiguous_or_invalid_string_configuration_is_rejected(group):
    with pytest.raises(ValueError):
        module().Monitor({"groups": [group]}, source="X")


def test_file_requires_explicit_opt_in_and_keeps_unknown_identity_in_memory(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    mod = module()
    profile = tmp_path / "config.json"
    monkeypatch.setattr(mod, "CONFIG", profile)
    monkeypatch.setattr(mod, "HISTORY", tmp_path / "history.json")
    settings = SimpleNamespace(get_meter_timezone=lambda: UTC, get=lambda key: 1)
    assert mod.configured(settings, "M3") is None
    for invalid in (
        {"alarms": "false"},
        {"groups": [GROUP, GROUP]},
        {"typo": True},
        [],
    ):
        profile.write_text(json.dumps(invalid))
        assert mod.configured(settings, "M3") is None
    profile.write_text("{}")
    instance = mod.configured(settings, "unknown")
    assert not instance.alarms
    assert instance.update(reading(0), NOON)["Strings/1/State"] == "unassigned"
    assert not mod.HISTORY.exists()
    profile.write_text(json.dumps(PROFILE))
    instance = mod.configured(settings, "M3")
    assert instance.alarms
    instance.update(reading(5), NOON + 5)
    assert mod.HISTORY.exists()


def test_no_alarm_clear_when_one_optional_read_is_missing(tmp_path):
    m = monitor(tmp_path / "log.json")

    def row(t, flags, fault):
        alerts = module().Alerts(flags, fault, NOON + t)
        return m.update(reading(t, alerts=alerts), NOON + t)

    first = row(0, None, 2062)
    assert json.loads(first["Health/History"]) == [[int(NOON), "2062", True]]
    second = row(60, (0, 0, 0), None)
    assert second["Health/History"] == first["Health/History"]
    third = row(120, (0, 0, 0), 0)
    assert json.loads(third["Health/History"])[-1] == [int(NOON + 120), "2062", False]


def test_unknown_fault_and_last_m3_bit_are_never_interpreted_as_all_clear():
    m = monitor()
    for i in range(40):
        flags = (0, 0, 0x8000 if i % 2 else 0)
        data = module().Alerts(flags, 65534, NOON + i)
        row = m.update(reading(i, alerts=data), NOON + i)
    assert "2094" in row["Health/Message"]
    assert "65534" in row["Health/Message"]
    assert len(json.loads(row["Health/History"])) == 32


def test_two_different_orientations_are_not_cross_compared():
    m = module().Monitor(
        {
            "groups": [
                dict(inputs=[1, 2], wp=[1000, 2000], window=[0, 1440]),
                dict(inputs=[3, 4], wp=[1000, 1000], window=[0, 1440]),
            ]
        },
        source="x",
        zone=UTC,
    )
    for t in range(0, 501, 10):
        sample = reading(t)
        sample.strings[2:] = [(500, 0.45), (500, 0.45)]
        row = m.update(sample, NOON + t)
    assert row["Strings/3/Ratio"] == 1
    assert row["Strings/3/LostKWhToday"] == 0


def test_missing_history_directory_cannot_stop_diagnostics(tmp_path):
    m = monitor(tmp_path / "missing" / "history.json")
    assert m.update(reading(1), NOON)["Health/Temperature"] == 44


def test_negative_or_sentinel_readings_are_missing_and_cannot_trigger_alerts():
    for invalid in ((3276.7, 1), (500, 327.67), (0, -1), (float("nan"), 3)):
        s = reading(1)
        s.strings[0] = invalid
        row = monitor().update(s, NOON)
        assert row[KEY + "State"] == "missing"
        assert row[KEY + "Power"] is None


def test_truncated_history_cannot_restore_a_spurious_temperature_peak(tmp_path):
    p = tmp_path / "log.json"
    monitor(p).update(reading(1, temp=63), NOON)
    saved = json.loads(p.read_text())
    # Exercise the v1 domain validator in the absence of a usable mirror.
    saved.pop("crc32")
    (tmp_path / "log.json.bak").unlink()
    for broken in (
        False,
        [dict(date="2026-02-01", max=600, stats={})],
        [dict(date="2026-02-01", max=63, stats={"1": [1, 2, -3]})],
        [dict(date="2026-02-01", max=63, stats=[])],
        [saved["days"][0]] * 2,
        [saved["days"][0]] * 4,
    ):
        p.write_text(json.dumps({**saved, "days": broken}))
        assert (
            monitor(p).update(reading(2, temp=30), NOON + 1)[
                "Health/TemperatureMaxToday"
            ]
            == 30
        )


def test_clipping_keeps_raw_power_but_resets_inferred_loss():
    from dataclasses import replace

    m = monitor()
    daylight(m, amps=0, end=290)
    row = m.update(replace(reading(300, 0), compare_allowed=False), NOON + 300)
    assert row[KEY + "State"] == "excluded"
    assert row[KEY + "Power"] == 0
    assert daylight(m, t=310, end=60, amps=0)[KEY + "State"] == "pending"


def test_transaction_failure_does_not_overwrite_previous_history(tmp_path, monkeypatch):
    p = tmp_path / "log.json"
    monitor(p).update(reading(0), NOON)
    before = p.read_bytes()

    def full(_):
        raise OSError("disk full")

    monkeypatch.setattr("os.fsync", full)
    row = monitor(p).update(reading(1, temp=55), NOON + 1)
    assert row["Health/TemperatureMaxToday"] == 55
    assert p.read_bytes() == before
    backup = tmp_path / "log.json.bak"
    assert backup.read_bytes() == before
    assert set(tmp_path.iterdir()) == {p, backup}


def test_profile_requires_group_layout():
    with pytest.raises(ValueError):
        module().Monitor({"groups": [{"inputs": [1, 2]}]}, source="lab")


@pytest.mark.parametrize(
    "bit,code",
    [(9, 2089), (10, 2090), (11, 2091), (12, 2092), (13, 2003), (14, 2093), (15, 2094)],
)
def test_m3_high_alarm_bits_are_localized(bit, code):
    data = module().Alerts((0, 0, 1 << bit), 0, NOON)
    en = monitor().update(reading(1, alerts=data), NOON)
    uk = monitor(language="uk").update(reading(1, alerts=data), NOON)
    assert en["Health/ActiveCodes"] == str(code)
    assert uk["Health/Message"] != en["Health/Message"]
    assert "Unknown" not in en["Health/Message"]
    assert "Невідоме" not in uk["Health/Message"]


def test_reused_block_cannot_extend_a_string_fault_across_recovery():
    m = monitor()
    confirmed = daylight(m, amps=0)
    repeated = m.update(reading(360, amps=0), NOON + 365)
    assert repeated[KEY + "State"] == "possible-disconnect"
    for name in ("ComparedSecondsToday", "LostKWhToday"):
        assert repeated[KEY + name] == confirmed[KEY + name]
    recovered = m.update(reading(370), NOON + 370)
    assert recovered[KEY + "State"] == "normal"
    again = m.update(reading(380, amps=0), NOON + 380)
    assert again[KEY + "State"] == "pending"
    assert again[KEY + "LostKWhToday"] == confirmed[KEY + "LostKWhToday"]
