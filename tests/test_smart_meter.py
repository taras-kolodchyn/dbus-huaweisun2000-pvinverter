"""Synthetic meter data in wire order, independent of the driver's register table."""

import struct
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock
from zoneinfo import ZoneInfo

import pytest

from dbus_huaweisun2000_pvinverter.smart_meter import SmartMeterMonitor, decode_meter
from dbus_huaweisun2000_pvinverter.meter_indicators import MeterIndicators
from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy


def meter_block(address=None, raw=None):
    payload = bytearray(
        struct.pack(
            ">H8i2h3iH6iH",
            1,
            2301,
            2312,
            2293,
            -210,
            0,
            123,
            -201,
            14,
            -876,
            5002,
            1234567,
            7654321,
            -152,
            1,
            4001,
            3982,
            3993,
            -480,
            -1,
            280,
            1,
        )
    )
    if address is not None:
        offset = (address - 37100) * 2
        payload[offset : offset + len(raw)] = raw
    return bytes(payload)


def test_three_phase_register_order_units_and_direction():
    assert decode_meter(meter_block()) == {
        "State": "online",
        "Status": 1,
        "Type": 1,
        "ModelDetection": 1,
        "Power": -201,
        "ReactivePower": 14,
        "PowerFactor": -0.876,
        "Frequency": 50.02,
        "Energy/Export": 12345.67,
        "Energy/Import": 76543.21,
        "Energy/Reactive": -1.52,
        "L1/Voltage": 230.1,
        "L2/Voltage": 231.2,
        "L3/Voltage": 229.3,
        "L1/Current": -2.1,
        "L2/Current": 0,
        "L3/Current": 1.23,
        "L1/Power": -480,
        "L2/Power": -1,
        "L3/Power": 280,
        "L1L2/Voltage": 400.1,
        "L2L3/Voltage": 398.2,
        "L3L1/Voltage": 399.3,
    }


@pytest.mark.parametrize(
    "address,raw,state",
    [
        (37100, 0, "offline"),
        (37100, 65535, "unavailable"),
        (37125, 99, "unavailable"),
        (37138, 0, "identifying"),
        (37138, 2, "mismatch"),
        (37138, 65535, "unavailable"),
    ],
)
def test_unreliable_meter_suppresses_measurements(address, raw, state):
    data = decode_meter(meter_block(address, struct.pack(">H", raw)))
    assert data["State"] == state
    for key in data.keys() - {"Status", "Type", "ModelDetection", "State"}:
        assert data[key] is None


def test_single_phase_suppresses_unused_channels():
    data = decode_meter(meter_block(37125, b"\0\0"))
    assert data["State"] == "online"
    assert data["L1/Current"] == -2.1
    assert data["L2/Current"] is data["L3/Power"] is data["L1L2/Voltage"] is None


@pytest.mark.parametrize("watts", [0, -1, 1000])
def test_power_preserves_native_sign_and_zero(watts):
    data = decode_meter(meter_block(37113, struct.pack(">i", watts)))
    assert data["Power"] == watts


def test_offline_meter_clears_readings_and_retries_slowly():
    clock = Mock(return_value=0)
    read = Mock(side_effect=[meter_block(37100, b"\0\0"), meter_block()])
    monitor = SmartMeterMonitor(read, clock=clock)
    data = monitor.poll()
    assert data["Status"] == 0
    assert data["LastUpdateTimestamp"] is data["Power"] is None
    clock.return_value = 59
    assert monitor.poll() is None
    clock.return_value = 60
    assert monitor.poll()["State"] == "online"
    assert read.call_count == 2


def test_indicator_channels_preserve_units_signs_and_valid_zero():
    service = MagicMock()
    paths = {}
    service.add_path.side_effect = lambda key, value, **kwargs: paths.update(
        {key: value}
    )
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 109)
    ui.publish({**decode_meter(meter_block()), "LastUpdateTimestamp": 1777777777})
    assert paths["/GenericInput/0/Settings/Type"] == 0
    assert paths["/GenericInput/0/Settings/ValidTypes"] == 1
    for index, (value, unit, decimals) in enumerate(
        [
            (201, "W", 0),
            (480, "W", 0),
            (1, "W", 0),
            (-280, "W", 0),
            (0, "kWh", 2),
            (0, "kWh", 2),
            (50.02, "Hz", 2),
            (0, "kWh", 2),
        ],
        start=1,
    ):
        root = f"/GenericInput/{index}/"
        assert paths[root + "Value"] == value
        assert paths[root + "Status"] == 0
        assert paths[root + "Settings/Group"] == "Huawei Smart Meter"
        assert paths[root + "Settings/Unit"] == unit
        assert paths[root + "Settings/Decimals"] == decimals
        assert paths[root + "Settings/Type"] == 1
        assert paths[root + "Settings/ValidTypes"] == 2
        if index in (1, 2, 3, 4, 8):
            remote = f"/GenericInput/{index + 10}/"
            assert paths[remote + "Value"] == value
            assert paths[remote + "Settings/ShowUIInput"] == 4
            assert paths[root + "Settings/ShowUIInput"] == 2
        else:
            assert paths[root + "Settings/ShowUIInput"] == 6
        if unit == "W":
            marker = "✳️ " if value < 0 else ""
            direction = "Export" if value < 0 else "Import"
            assert paths[remote + "Settings/PrimaryLabel"] == marker + direction
            expected = (
                '<font color="#69c65e">• Export</font>' if value < 0 else "Import"
            )
            assert paths[root + "Settings/PrimaryLabel"] == expected
    ui.publish(decode_meter(meter_block(37113, bytes(4))))
    assert paths["/GenericInput/1/Value"] == 0
    assert paths["/GenericInput/1/Settings/ShowUIInput"] == 2


def test_ukrainian_indicators_follow_gx_language_without_touching_history(tmp_path):
    service = MagicMock()
    paths = {}
    service.add_path.side_effect = lambda key, value, **kw: paths.update({key: value})
    service.__enter__.return_value = paths
    history = tmp_path / "history"
    energy = MeterEnergy(history, zone=UTC)
    ui = MeterIndicators(service, 101, energy, language="uk")
    selector = "/SwitchableOutput/output_1/"
    periods = [
        "Сьогодні",
        "Учора",
        "Цей тиждень",
        "Цей місяць",
        "Цей рік",
        "За весь час",
    ]
    assert paths[selector + "Settings/Labels"] == periods
    assert paths[selector + "Name"] == "Період обліку"
    assert paths[selector + "Settings/CustomName"] == "Період обліку"
    assert paths["/GenericInput/0/Settings/Labels"][0] == "Очікування"
    assert paths["/GenericInput/0/Settings/PrimaryLabel"] == "Стан"
    assert paths["/GenericInput/9/Settings/Labels"] == ["Немає даних", "Частково"]
    assert paths["/GenericInput/9/Name"] == "Історія обліку"
    first = datetime(2026, 12, 29, 8, 57, tzinfo=UTC).timestamp()
    sample = {**decode_meter(meter_block()), "LastUpdateTimestamp": first}
    ui.publish(sample)
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "З 29.12 08:57"
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Лічильник онлайн"
    assert paths["/GenericInput/1/Name"] == "Загальна потужність"
    assert paths["/GenericInput/11/Settings/CustomName"] == "Загальна потужність"
    assert paths["/GenericInput/11/Settings/PrimaryLabel"] == "Імпорт"
    assert paths["/GenericInput/14/Name"] == "Потужність L3"
    assert paths["/GenericInput/14/Settings/PrimaryLabel"] == "✳️ Експорт"
    assert paths["/GenericInput/4/Settings/PrimaryLabel"] == (
        '<font color="#69c65e">• Експорт</font>'
    )
    assert paths["/GenericInput/5/Name"] == "Отримано"
    assert paths["/GenericInput/6/Name"] == "Віддано"
    assert paths["/GenericInput/5/Settings/Unit"] == "kWh"
    ui.publish({**sample, "LastUpdateTimestamp": first + 60, "Power": 0})
    assert paths["/GenericInput/1/Settings/PrimaryLabel"] == "Без обміну"
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "29.12 08:57–08:58"
    assert ui._change_period(selector + "Dimming", 1)
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "28.12"
    midnight = datetime(2026, 12, 30, tzinfo=UTC).timestamp()
    ui.publish(
        {**sample, "LastUpdateTimestamp": midnight, "Energy/Export": 12345.67 + 3}
    )
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "29.12 08:57–24:00"
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "✳️ Учора"
    assert paths["/GenericInput/18/Value"] == -3
    saved = history.read_bytes()
    original = paths.copy()
    ui.set_language("en")
    assert paths[selector + "Name"] == "Energy period"
    assert paths[selector + "Settings/Labels"][1] == "Yesterday"
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "29 Dec 08:57–24:00"
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "✳️ Yesterday"
    assert paths["/GenericInput/1/Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/14/Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/18/Value"] == -3
    ui.set_language("uk")
    assert paths == original
    assert energy.period == 1 and history.read_bytes() == saved
    service.register.assert_called_once()
    for index, caption in enumerate(periods):
        assert ui._change_period(selector + "Dimming", index)
        assert paths["/GenericInput/5/Settings/PrimaryLabel"] == caption
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "За весь час"
    ui.set_language(None)
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "All time"


def test_language_switch_updates_offline_status_and_both_displays():
    service = MagicMock()
    paths = {}
    service.add_path.side_effect = lambda key, value, **kw: paths.update({key: value})
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101)
    ui.publish({"State": "read-error"})
    ui.set_language("uk-UA")
    states = "/GenericInput/0/"
    assert paths[states + "Name"] == "Лічильник"
    assert (
        paths[states + "Settings/Labels"][paths[states + "Value"]] == "Помилка читання"
    )
    ui.publish({**decode_meter(meter_block()), "State": "partial"})
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Неповні дані"
    assert paths["/GenericInput/14/Settings/PrimaryLabel"] == "✳️ Експорт"
    ui.set_language("de")
    assert paths["/GenericInput/14/Settings/PrimaryLabel"] == "✳️ Export"
    assert paths["/GenericInput/4/Settings/PrimaryLabel"] == (
        '<font color="#69c65e">• Export</font>'
    )
    assert paths[states + "Name"] == "Meter"
    assert paths[states + "Settings/Labels"][paths[states + "Value"]] == "Partial"
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Meter partial"


def test_vrm_keeps_channel_metadata_through_missing_history_and_recovery():
    service = MagicMock()
    paths = {}
    service.add_path.side_effect = lambda key, value, **kwargs: paths.update(
        {key: value}
    )
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101, MeterEnergy(zone=UTC))
    sample = {**decode_meter(meter_block()), "LastUpdateTimestamp": 1777777777}
    selector = "/SwitchableOutput/output_1/Dimming"
    remote = {0, 5, 6, 7, 9, 11, 12, 13, 14, 18}
    today = remote - {0}  # Meter status shares the frequency card.

    def check(expected):
        shown = set()
        for i in remote:
            root = f"/GenericInput/{i}/"
            # A null Value makes the VRM dashboard forget the channel metadata.
            assert paths[root + "Value"] is not None
            visible = paths[root + "Settings/ShowUIInput"] & 4
            if i == 0 and 7 in expected:
                assert paths[root + "Status"] == 0
                assert paths[root + "Value"] == 1
            else:
                assert paths[root + "Status"] == int(not visible)
            if visible:
                shown.add(i)
        assert shown == expected

    check({0})
    ui.publish(sample)
    check(today)
    assert ui._change_period(selector, 1)
    check({9})
    assert paths["/GenericInput/9/Settings/Labels"] == ["No data", "Partial"]
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "2 May"
    assert ui._change_period(selector, 5)
    check({5, 6, 18})
    assert paths["/GenericInput/18/Value"] == 64197.54
    assert ui._change_period(selector, 0)
    check(today)
    ui.publish({"State": "read-error"})
    check({0})
    ui.publish(sample)
    check(today)
    assert paths["/GenericInput/14/Value"] == -280


def test_indicator_visibility_follows_available_measurements():
    service = MagicMock()
    paths = {}
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101)
    ui.publish(decode_meter(meter_block(37125, bytes(2))))
    assert paths["/GenericInput/2/Value"] == 480
    assert paths["/GenericInput/3/Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/4/Value"] is None
    ui.publish(decode_meter(meter_block(37113, bytes.fromhex("7fffffff"))))
    assert paths["/GenericInput/1/Value"] is None
    assert paths["/GenericInput/1/Status"] == 1
    assert paths["/GenericInput/1/Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/3/Settings/ShowUIInput"] == 2
    assert paths["/GenericInput/4/Value"] == -280
    ui.publish(decode_meter(meter_block(37138, b"\0\2")))
    for index in (*range(1, 10), 11, 12, 13, 14, 18):
        root = f"/GenericInput/{index}/"
        assert paths[root + "Status"] == 1
        assert paths[root + "Value"] == (None if index in (1, 2, 3, 4, 8) else 0)
        assert paths[root + "Settings/ShowUIInput"] == 0


def test_victron_signs_on_display_keep_raw_sample_and_independent_energy_totals():
    service = MagicMock()
    paths = {}
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101, MeterEnergy(zone=UTC))
    now = datetime(2026, 2, 7, 12, tzinfo=UTC).timestamp()
    first = {**decode_meter(meter_block()), "LastUpdateTimestamp": now}
    ui.publish(first)
    second = {
        **first,
        "LastUpdateTimestamp": now + 3600,
        "Power": 1400,
        "Energy/Import": 76543.44,
        "Energy/Export": 12346.90,
    }
    ui.publish(second)
    assert second["Power"] == 1400
    assert paths["/GenericInput/1/Value"] == -1400
    assert paths["/GenericInput/5/Value"] == 0.23
    assert paths["/GenericInput/6/Value"] == 1.23
    assert paths["/GenericInput/8/Value"] == -1
    assert (
        paths["/GenericInput/8/Settings/PrimaryLabel"]
        == '<font color="#69c65e">• Today</font>'
    )
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "✳️ Today"
    assert paths["/GenericInput/11/Settings/PrimaryLabel"] == "✳️ Export"
    assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "7 Feb 12:00–13:00"
    assert paths["/GenericInput/9/Value"] == 1
    assert paths["/GenericInput/9/Settings/ShowUIInput"] == 6
    assert ui._change_period("/SwitchableOutput/output_1/Dimming", 5)
    assert paths["/GenericInput/1/Value"] is None
    assert paths["/GenericInput/5/Value"] == 76543.44
    assert paths["/GenericInput/6/Value"] == 12346.90
    assert paths["/GenericInput/8/Value"] == 64196.54
    assert paths["/GenericInput/8/Settings/PrimaryLabel"] == "All time"
    assert paths["/GenericInput/18/Settings/PrimaryLabel"] == "All time"
    assert paths["/GenericInput/9/Settings/ShowUIInput"] == 0
    ui.publish({**second, "Power": 0})
    assert ui._change_period("/SwitchableOutput/output_1/Dimming", 0)
    for index in (1, 11):
        assert paths[f"/GenericInput/{index}/Value"] == 0
        assert paths[f"/GenericInput/{index}/Settings/PrimaryLabel"] == "No net flow"


def test_history_dates_on_both_panels_track_gx_midnight_and_persist(tmp_path):
    zone = ZoneInfo("Europe/Kyiv")
    service = MagicMock()
    paths = {}
    service.__enter__.return_value = paths
    history = tmp_path / "history"
    selector = "/SwitchableOutput/output_1/Dimming"
    info = "/GenericInput/9/"
    ui = MeterIndicators(service, 101, MeterEnergy(history, zone=zone))

    def publish(local, imported):
        stamp = datetime.fromisoformat(local).replace(tzinfo=zone).timestamp()
        ui.publish(
            {
                **decode_meter(meter_block()),
                "LastUpdateTimestamp": stamp,
                "Energy/Import": imported,
            }
        )

    def check(label, code):
        assert paths[info + "Settings/ShowUIInput"] == 6
        assert paths[info + "Status"] == 0
        assert paths[info + "Settings/PrimaryLabel"] == label
        assert paths[info + "Value"] == code

    publish("2026-12-29T08:57", 100)
    check("Since 29 Dec 08:57", 1)
    assert ui._change_period(selector, 3)
    publish("2026-12-29T11:11", 103)
    check("29 Dec 08:57–11:11", 1)
    for index in (5, 6, 8, 18):
        assert paths[f"/GenericInput/{index}/Settings/PrimaryLabel"] == "This month"

    ui = MeterIndicators(service, 101, MeterEnergy(history, zone=zone))
    publish("2026-12-30T00:01", 114)
    publish("2026-12-30T12:00", 122)
    check("29 Dec 08:57–30 Dec", 1)
    assert paths["/GenericInput/5/Value"] == 22
    assert ui._change_period(selector, 1)
    check("29 Dec 08:57–24:00", 1)
    assert paths["/GenericInput/5/Value"] == 14
    assert ui._change_period(selector, 0)
    assert paths[info + "Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/5/Value"] == 8
    publish("2026-12-31T03:00", 133)
    assert ui._change_period(selector, 1)
    check("30 Dec", 0)
    assert paths["/GenericInput/5/Settings/ShowUIInput"] == 0
    ui.publish({"State": "read-error"})
    check("Yesterday", 0)


@pytest.mark.parametrize("earlier_history", [False, True])
def test_year_to_month_uses_available_history_and_relabels_both_panels(earlier_history):
    service = MagicMock()
    paths = {}
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101, MeterEnergy(zone=UTC), language="uk")

    def publish(stamp, imported, exported):
        ui.publish(
            {
                **decode_meter(meter_block()),
                "LastUpdateTimestamp": datetime.fromisoformat(stamp).timestamp(),
                "Energy/Import": imported,
                "Energy/Export": exported,
            }
        )

    if earlier_history:
        publish("2026-01-01T00:00Z", 100, 10)
        publish("2026-12-01T00:00Z", 400, 50)
    publish("2026-12-29T08:57Z", 450, 55)
    publish("2026-12-30T12:00Z", 480, 60)

    def check(period, label, totals):
        assert ui._change_period("/SwitchableOutput/output_1/Dimming", period)
        for index, value in zip((5, 6, 8, 18), (*totals, totals[-1]), strict=True):
            root = f"/GenericInput/{index}/"
            assert paths[root + "Settings/PrimaryLabel"] == label
            assert paths[root + "Value"] == value
        assert paths["/GenericInput/9/Settings/ShowUIInput"] == (
            0 if earlier_history else 6
        )
        if not earlier_history:
            assert paths["/GenericInput/9/Settings/PrimaryLabel"] == "29.12 08:57–30.12"

    check(4, "Цей рік", (380, 50, 330) if earlier_history else (30, 5, 25))
    check(3, "Цей місяць", (80, 10, 70) if earlier_history else (30, 5, 25))


@pytest.mark.parametrize("period", range(1, 6))
def test_history_hides_live_channels_until_today_is_selected(period):
    service = MagicMock()
    paths = {}
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101, MeterEnergy(zone=UTC))
    midnight = datetime(2026, 2, 7, tzinfo=UTC).timestamp()
    sample = {**decode_meter(meter_block()), "LastUpdateTimestamp": midnight}
    ui.publish(sample)
    ui.publish(
        {**sample, "LastUpdateTimestamp": midnight + 86400, "Energy/Import": 76545.21}
    )
    selector = "/SwitchableOutput/output_1/Dimming"
    assert ui._change_period(selector, period)
    for step in range(2):
        for index in (0, 1, 2, 3, 4, 7, 11, 12, 13, 14):
            root = f"/GenericInput/{index}/"
            assert paths[root + "Settings/ShowUIInput"] == 0
            assert paths[root + "Status"] == 1
        for index in (5, 6, 8, 18):
            assert paths[f"/GenericInput/{index}/Settings/ShowUIInput"]
        if period == 1:
            assert paths["/GenericInput/5/Value"] == 2
            assert paths["/GenericInput/18/Value"] == 2
        ui.publish(
            {
                **sample,
                "LastUpdateTimestamp": midnight + 86500 + step,
                "Power": 456,
                "Energy/Import": 76546.21,
            }
        )
    assert ui._change_period(selector, 0)
    assert paths["/GenericInput/1/Value"] == paths["/GenericInput/11/Value"] == -456
    assert paths["/GenericInput/0/Settings/ShowUIInput"] == 0
    assert paths["/GenericInput/7/Settings/ShowUIInput"] == 6
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Meter online"
    assert paths["/GenericInput/5/Value"] == 1


@pytest.mark.parametrize("flag", [2, 4], ids=["gx", "vrm"])
def test_two_columns_include_history_status_and_all_measurements(flag):
    service = MagicMock()
    paths = {}
    service.add_path.side_effect = lambda key, value, **kw: paths.update({key: value})
    service.__enter__.return_value = paths
    ui = MeterIndicators(service, 101, MeterEnergy(zone=UTC))
    sample = {**decode_meter(meter_block()), "LastUpdateTimestamp": 1777777777}
    selector = "/SwitchableOutput/output_1/"

    def visible():
        cards = [
            paths[p.removesuffix("Settings/ShowUIInput") + "Name"]
            for p, value in paths.items()
            if p.endswith("/Settings/ShowUIInput") and value & flag
        ]
        controls = [
            p.removesuffix("Settings/ShowUIControl")
            for p, value in paths.items()
            if p.endswith("/Settings/ShowUIControl") and value & flag
        ]
        assert len(controls) == 6
        assert {paths[p + "Settings/Group"] for p in controls} == {
            "Huawei · Energy period"
        }
        assert len(cards) <= 10
        assert len(set(cards)) == len(cards)
        return set(cards)

    assert visible() == {"Meter"}
    ui.publish(sample)
    today = visible()
    assert today == {
        "Total power",
        "L1 power",
        "L2 power",
        "L3 power",
        "Grid frequency",
        "Imported energy",
        "Exported energy",
        "Balance (+Imp / -Exp)",
        "Energy history",
    }
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Meter online"
    assert paths["/GenericInput/0/Value"] == 1
    ui.publish({**sample, "State": "partial", "Frequency": None})
    assert visible() == (today - {"Grid frequency"}) | {"Meter"}
    assert paths["/GenericInput/0/Value"] == 2
    ui.publish({**sample, "State": "partial", "L1/Power": None})
    assert visible() == today - {"L1 power"}
    assert paths["/GenericInput/7/Settings/PrimaryLabel"] == "Meter partial"
    ui.publish({"State": "inverter-offline"})
    assert visible() == {"Meter"}
    ui.publish(sample)
    assert visible() == today
    for period in range(1, 6):
        assert ui._change_period(selector + "Dimming", period)
        assert visible() <= {
            "Energy history",
            "Imported energy",
            "Exported energy",
            "Balance (+Imp / -Exp)",
        }
    assert ui._change_period(selector + "Dimming", 0)
    assert visible() == today


@pytest.mark.parametrize(
    "address,raw,key",
    [
        (37101, "7fffffff", "L1/Voltage"),
        (37107, "80000000", "L1/Current"),
        (37117, "7fff", "PowerFactor"),
        (37117, "03e9", "PowerFactor"),
        (37118, "8000", "Frequency"),
        (37121, "7fffffff", "Energy/Import"),
    ],
)
def test_bad_field_does_not_corrupt_other_values(address, raw, key):
    data = decode_meter(meter_block(address, bytes.fromhex(raw)))
    assert data["State"] == "partial"
    assert data[key] is None
    assert data["Power"] == -201
    assert data["L2/Power"] == -1


@pytest.mark.parametrize("failure", [TimeoutError(), b"", bytes(77), bytes(80)])
def test_one_read_per_sample_backoff_and_recovery(failure):
    clock = Mock(return_value=0)
    read = Mock(side_effect=[meter_block(), failure, meter_block()])
    monitor = SmartMeterMonitor(read, clock=clock)
    data = monitor.poll()
    read.assert_called_once_with(37100, quantity=39, retries=1, retry_delay=0)
    assert data["Power"] == -201
    assert data["LastUpdateTimestamp"] > 0
    clock.return_value = 4.9
    assert monitor.poll() is None
    clock.return_value = 5
    data = monitor.poll()
    assert data["State"] == "read-error"
    assert data["Power"] is data["LastUpdateTimestamp"] is None
    clock.return_value = 64
    assert monitor.poll() is None
    assert read.call_count == 2
    clock.return_value = 65
    assert monitor.poll()["Power"] == -201
    assert read.call_count == 3
