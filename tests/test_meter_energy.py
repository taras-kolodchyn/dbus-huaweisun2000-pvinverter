import json
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy, Reading


def sample(when, imported, exported, *, zone=UTC, state="online"):
    return {
        "State": state,
        "LastUpdateTimestamp": datetime.fromisoformat(when)
        .replace(tzinfo=zone)
        .timestamp(),
        "Energy/Import": imported,
        "Energy/Export": exported,
    }


def test_switching_periods_uses_same_counters_and_victron_balance_sign():
    energy = MeterEnergy(zone=UTC)
    assert energy.period == 0
    assert energy.reading() == Reading()
    for data in (
        ("2026-01-01", 100, 200),
        ("2026-12-01", 120, 300),
        ("2026-12-28", 130, 380),  # Monday
        ("2026-12-29", 170, 388),
        ("2026-12-30T00:00:05", 200, 390),
        ("2026-12-30T08:17:00", 201.11, 390.01),
    ):
        energy.observe(sample(*data))
    assert energy.reading().balance == 1.10
    for period, (imports, exports, balance) in enumerate(
        [
            (1.11, 0.01, 1.10),
            (30, 2, 28),
            (71.11, 10.01, 61.10),
            (81.11, 90.01, -8.90),
            (101.11, 190.01, -88.90),
            (201.11, 390.01, -188.90),
        ]
    ):
        assert energy.select(period)
        assert energy.reading() == Reading(imports, exports)
        assert energy.reading().balance == balance


def test_persist_partial_first_day_and_selection_without_writing_each_poll(tmp_path):
    path = tmp_path / "history.json"
    energy = MeterEnergy(path, zone=UTC, source="A")
    energy.observe(sample("2026-12-29T08:17", 100.46, 200.55))
    assert energy.reading() == Reading(0, 0, True)
    assert energy.select(1)
    assert energy.reading().balance is None
    restored = MeterEnergy(path, zone=UTC, source="A")
    assert restored.period == 1 and restored.reading().balance is None
    assert restored.select(0)
    restored._save = Mock()
    restored.observe(sample("2026-12-29T08:22", 100.78, 200.55))
    assert restored.reading() == Reading(0.32, 0, True)
    assert restored.reading().balance == 0.32
    assert restored.select(0)
    restored._save.assert_not_called()
    for period in (2, 3, 4):
        assert restored.select(period)
        assert restored.reading() == Reading(0.32, 0, True)
    restored.observe(sample("2026-12-30", 103.46, 200.55))
    assert restored.select(1)
    assert restored.reading() == Reading(3, 0, True)
    other = MeterEnergy(path, zone=UTC, source="B")
    other.observe(sample("2026-12-30", 50000, 60000))
    assert other.period == 0
    assert other.select(1) and other.reading() == Reading()


@pytest.mark.parametrize("day,hours", [("2026-03-29", 23), ("2026-10-25", 25)])
def test_dst_tracks_local_midnight_not_24_hours(day, hours):
    zone = ZoneInfo("Europe/Kyiv")
    energy = MeterEnergy(zone=zone)
    initial = sample(day, 1, 2, zone=zone)
    energy.observe(initial)
    initial["LastUpdateTimestamp"] += hours * 3600
    initial["Energy/Export"] = 5
    energy.observe(initial)
    assert energy.reading() == Reading(0, 0)
    assert energy.select(1) and energy.reading() == Reading(0, 3)


def test_missed_midnight_does_not_credit_todays_import_to_yesterday():
    energy = MeterEnergy(zone=UTC)
    energy.observe(sample("2026-12-31", 12, 20))
    energy.observe(sample("2027-01-01T01:30", 18, 21))
    assert energy.select(1) and energy.reading() == Reading()
    assert energy.summary().missing_day.isoformat() == "2026-12-31"
    energy.observe(sample("2027-01-01T02:30", 20, 23))
    for period in (0, 3, 4):
        assert energy.select(period) and energy.reading() == Reading(2, 2, True)
    assert energy.select(2) and energy.reading() == Reading(8, 3, True)
    energy.observe(sample("2027-01-04", 27, 30))
    assert energy.reading() == Reading(0, 0)
    assert energy.select(1) and energy.reading() == Reading()


def test_partial_week_spanning_new_year_uses_actual_first_and_last_readings():
    zone = ZoneInfo("Europe/Kyiv")
    energy = MeterEnergy(zone=zone)
    energy.observe(sample("2026-12-29T08:57", 100, 50, zone=zone))
    energy.observe(sample("2027-01-01T00:01", 112, 53, zone=zone))
    energy.observe(sample("2027-01-01T11:35", 115, 54, zone=zone))
    assert energy.select(2)
    week = energy.summary()
    assert week.reading == Reading(15, 4, True)
    assert week.first.isoformat() == "2026-12-29T08:57:00+02:00"
    assert week.last.isoformat() == "2027-01-01T11:35:00+02:00"
    assert energy.select(4) and energy.reading() == Reading(3, 1)
    assert energy.select(5)
    assert energy.summary().first is None and energy.summary().last is None


@pytest.mark.parametrize("invalid", [None, False, "0", [0], 1.8, -1, 6, float("nan")])
def test_invalid_dropdown_is_rejected_without_modifying_selection(invalid):
    energy = MeterEnergy()
    assert energy.select(3.0)
    assert not energy.select(invalid)
    assert energy.period == 3


def test_disconnect_invalid_counter_and_clock_rollback_do_not_erase_history():
    energy = MeterEnergy(zone=UTC)
    energy.observe(sample("2026-12-29", 120, 0))
    for bad in (
        {"State": "read-error"},
        sample("2026-12-29T10:00", None, 2, state="partial"),
        sample("2026-12-29T11:00", 135, -1),
        sample("1970-01-01", 1, 0),
    ):
        energy.observe(bad)
        assert energy.reading().balance is None
    energy.observe(sample("2026-12-29T14:00", 140, 10, state="partial"))
    assert energy.reading() == Reading(20, 10)
    energy.observe(sample("2026-12-29T14:01", 0, 0))
    assert energy.reading().balance is None
    energy.observe(sample("2026-12-29T14:02", 142, 11))
    assert energy.reading() == Reading(22, 11)
    energy.observe(sample("2026-12-29T15:00", 5, 11))
    assert energy.reading().balance is None
    energy.observe(sample("2026-12-29T15:00:05", 5, 11))
    assert energy.reading() == Reading(0, 0, True)
    energy.observe(sample("2026-12-29T16:00", 5, 13))
    assert energy.reading() == Reading(0, 2, True)
    assert energy.select(5) and energy.reading() == Reading(5, 13)


def test_truncated_history_and_failed_save_keep_monitoring(tmp_path, caplog):
    path = tmp_path / "data.json"
    path.write_text('{"version":')
    energy = MeterEnergy(path, zone=UTC)
    assert "Ignoring unreadable" in caplog.text
    energy.observe(sample("2026-12-29", 100, 20))
    assert json.loads(path.read_text())["period"] == 0
    energy = MeterEnergy(tmp_path / "missing" / "file", zone=UTC)
    energy.observe(sample("2026-12-29", 100, 20))
    assert "only in memory" in caplog.text
    energy.observe(sample("2026-12-29T15:00", 105, 26))
    assert energy.reading().balance == -1


def test_history_is_bounded_and_keeps_january_first_in_leap_year():
    energy = MeterEnergy(zone=UTC)
    start = datetime(2023, 12, 1)
    for i in range(397):
        energy.observe(sample((start + timedelta(days=i)).isoformat(), i, 0))
    assert len(energy._days) == 370
    assert energy.select(4) and energy.reading() == Reading(365, 0)


@pytest.mark.parametrize(
    "period,points",
    [
        (6, [[100, 1, 1]]),
        (1, [[100, -1, 2]]),
        (1, [[100, 10, 20], [86410, 9, 30]]),
        (1, [[100, 10, 20], [200, 20, 30]]),
    ],
)
def test_corrupt_but_parseable_history_cannot_seed_today(tmp_path, period, points):
    path = tmp_path / "history.json"
    path.write_text(json.dumps(dict(version=1, source="A", period=period, days=points)))
    energy = MeterEnergy(path, zone=UTC, source="A")
    energy.observe(sample("2026-12-30T12:00", 20, 30))
    assert energy.period == 0
    assert energy.reading() == Reading(0, 0, True)
    energy.observe(sample("2026-12-29T12:00", 22, 30))
    energy.observe(sample("2026-12-30T12:30", 23, 31))
    assert energy.reading() == Reading(3, 1, True)


@pytest.mark.parametrize(
    "clock,partial", [("00:01:59", False), ("00:02:00", False), ("00:02:01", True)]
)
def test_first_sample_midnight_grace_includes_exactly_two_minutes(clock, partial):
    energy = MeterEnergy(zone=UTC)
    energy.observe(sample("2027-01-01T" + clock, 110, 27))
    assert energy.reading().partial is partial


def test_balance_requires_both_counters():
    assert Reading(None, 1).balance is None
    assert Reading(1, None).balance is None


def test_transient_midnight_io_failure_keeps_first_point_after_restart(
    tmp_path, monkeypatch
):
    path = tmp_path / "meter.json"
    energy = MeterEnergy(path, zone=UTC)
    energy.observe(sample("2027-01-01", 100, 20))
    with monkeypatch.context() as patch:
        patch.setattr("os.fsync", Mock(side_effect=OSError("temporary failure")))
        energy.observe(sample("2027-01-02T00:00:01", 120, 24))
    energy.observe(sample("2027-01-02T08:00", 128, 26))
    restored = MeterEnergy(path, zone=UTC)
    restored.observe(sample("2027-01-02T08:00:01", 128, 26))
    assert restored.reading() == Reading(8, 2)
    assert restored.reading().balance == 6


@pytest.mark.parametrize("damage", ["missing", "truncated", "counter"])
def test_mirror_recovers_today_only_for_same_source(tmp_path, damage):
    path = tmp_path / "meter.json"
    energy = MeterEnergy(path, zone=UTC, source="one")
    energy.observe(sample("2027-01-01", 100, 20))
    if damage == "missing":
        path.unlink()
    elif damage == "truncated":
        path.write_text('{"version":')
    else:
        data = json.loads(path.read_text())
        data["days"][0][1] = 9000
        path.write_text(json.dumps(data))
    observation = sample("2027-01-01T08:00", 108, 22)
    restored = MeterEnergy(path, zone=UTC, source="one")
    restored.observe(observation)
    assert restored.reading() == Reading(8, 2)
    other = MeterEnergy(path, zone=UTC, source="two")
    other.observe(observation)
    assert other.reading() == Reading(0, 0, True)


@pytest.mark.parametrize("size,accepted", [(370, True), (371, False)])
def test_history_retention_bound_includes_exact_limit_and_zero_opening(
    tmp_path, size, accepted
):
    path = tmp_path / "history"
    rows = [[1704067200 + i * 86400, i, 0] for i in range(size)]
    path.write_text(json.dumps(dict(version=1, period=1, source="A", days=rows)))
    energy = MeterEnergy(path, source="A", zone=UTC)
    assert energy.period == int(accepted)


@pytest.mark.parametrize("rows", [{}, [[1798761600, 1.5, 1]], [[1798761600, True, 2]]])
def test_openings_must_be_a_list_of_integer_counters(tmp_path, rows):
    path = tmp_path / "history"
    path.write_text(json.dumps(dict(version=1, period=1, source="A", days=rows)))
    assert MeterEnergy(path, source="A", zone=UTC).period == 0


def test_midnight_disk_full_worker_retry_and_corrupt_restart(tmp_path):
    import errno
    from threading import Event
    from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter
    from dbus_huaweisun2000_pvinverter.history import write_snapshot

    path = tmp_path / "meter.json"
    attempted, full = Event(), Event()

    def persist(target, data):
        if full.is_set():
            attempted.set()
            raise OSError(errno.ENOSPC, "no space")
        write_snapshot(target, data)

    with HistoryWriter(write=persist, retry=0.01) as writer:
        energy = MeterEnergy(path, zone=UTC, writer=writer)
        energy.observe(sample("2027-01-01", 100, 20))
        assert writer.flush(2)
        full.set()
        energy.observe(sample("2027-01-02T00:00:01", 120, 24))
        assert attempted.wait(2)
        energy.observe(sample("2027-01-02T00:00:40", 121, 24))
        full.clear()
        assert writer.flush(2) and writer.status().failures >= 1
    path.write_text("{")
    restored = MeterEnergy(path, zone=UTC)
    restored.observe(sample("2027-01-02T08:00:01", 128, 26))
    assert restored.reading() == Reading(8, 2)
    assert restored.reading().balance == 6
    restored.select(1)
    assert restored.reading() == Reading(20, 4)
