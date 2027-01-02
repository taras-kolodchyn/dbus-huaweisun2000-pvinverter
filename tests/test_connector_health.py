"""Connector health and data validity."""

import pytest
from driver_lab.measurements import (
    DiagnosticDongle,
    build_values,
    cm,
    datatypes,
    registers,
)


def test_diagnostics_reuse_existing_string_and_health_blocks_without_extra_queries():
    client = DiagnosticDongle(values=build_values())
    now = 42
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    c.enable_diagnostics(alarms=False)
    sample = c.getData()
    first = c.diagnostic_sample
    assert first.strings[0] == (420, 5)
    assert (first.temperature, first.efficiency, first.resistance) == (43.2, 96.25, 2.5)
    assert first.alerts is None
    now += 1
    c.getData()
    assert c.diagnostic_sample.stamp == first.stamp
    ref = DiagnosticDongle(values=build_values())
    ordinary = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: ref, time_fn=lambda: now
    )
    assert ordinary.getData() == sample
    ordinary.getData()
    assert ref.read_range_calls == client.read_range_calls
    assert ref.read_calls == client.read_calls


def test_opt_in_alarms_are_throttled_and_never_hide_protocol_errors():
    client = DiagnosticDongle(values=build_values())
    now = 1
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    c.enable_diagnostics(alarms=True)
    c.getData()
    assert c.diagnostic_sample.alerts.words == (128, 4, 64)
    assert c.diagnostic_sample.alerts.fault == 2062
    now = 60
    c.getData()
    assert client.read_range_calls.count((32008, 32010)) == 1
    assert client.read_range_calls.count((32090, 32090)) == 1
    client.failed = True
    now = 61
    assert c.getData()["/StatusCode"] == 7
    assert c.diagnostic_sample.alerts.words is None
    assert c.diagnostic_sample.alerts.fault is None
    client.failed = False
    client.invalid = True
    now = 121
    with pytest.raises(cm.inverter.InvalidResponseError):
        c.getData()
    assert c.diagnostic_sample is None
    assert not c.power_sample_valid


def test_expired_string_cache_does_not_appear_live_in_diagnostics():
    class Failure(DiagnosticDongle):
        def read_range(self, start, *args, **kwargs):
            if start == 32016 and self.failed:
                raise TimeoutError("cached PV readings only")
            return super().read_range(start, *args, **kwargs)

    client = Failure(values=build_values())
    now = 0
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    c.enable_diagnostics(alarms=False)
    c.getData()
    client.failed = True
    now = 3
    data = c.getData()
    for path in ("/Pv/V", "/Pv/I", "/Dc/0/Voltage", "/Dc/0/Current"):
        assert data[path] is None
    assert data["/Ac/Power"] is not None
    assert c.diagnostic_sample.strings == []
    assert c.diagnostic_sample.temperature == 43.2
    client.failed = False
    now = 6
    c.getData()
    assert c.diagnostic_sample.strings[0] == (420, 5)


def test_rejected_alarm_word_never_disables_fault_code_or_repeats_after_reject():
    class NoFlags(DiagnosticDongle):
        attempts = 0

        def read_range(self, start, *args, **kwargs):
            if start == 32008:
                self.attempts += 1
                raise cm.inverter.UnsupportedRegisterError(32008, 3, "IllegalAddress")
            return super().read_range(start, *args, **kwargs)

    client = NoFlags(values=build_values())
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    c.enable_diagnostics(alarms=True)
    for now in (1, 61, 121):
        c.getData()
        assert c.diagnostic_sample.alerts.words is None
        assert c.diagnostic_sample.alerts.fault == 2062
    assert client.attempts == 1


@pytest.mark.parametrize("rating,eligible", [(0, False), (1800, False), (30000, True)])
def test_zero_rating_or_clipping_never_confirms_a_weak_string(rating, eligible):
    class Rated(DiagnosticDongle):
        def read_range(self, start, *args, **kwargs):
            if start == 30075:
                return rating.to_bytes(4, "big")
            return super().read_range(start, *args, **kwargs)

    client = Rated(values=build_values())
    c = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: client)
    c.enable_diagnostics(alarms=False)
    assert c.getData()["/Ac/Power"] == 1800
    assert c.diagnostic_sample.compare_allowed is eligible


def test_health_sentinels_never_appear_as_measurements():
    class Sentinel(DiagnosticDongle):
        def read_range(self, start, *args, **kwargs):
            block = bytearray(super().read_range(start, *args, **kwargs))
            if start == 32016:
                i = 2 * (32086 - start)
                block[i : i + 6] = bytes.fromhex("ffff 8000 ffff")
            return bytes(block)

    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: Sentinel(values=build_values())
    )
    c.enable_diagnostics(alarms=False)
    c.getData()
    sample = c.diagnostic_sample
    assert sample.temperature is sample.efficiency is sample.resistance is None


def test_block_preserves_text_for_unscaled_identity_and_rejects_text_power(monkeypatch):
    from dbus_huaweisun2000_pvinverter.modbus_groups import _decode_range_register

    model = registers.InverterEquipmentRegister.Model
    payload = b"\0\0" + b"SUN2000".ljust(2 * model.value.quantity, b"\0")
    assert _decode_range_register(payload, model.value.address - 1, model) == "SUN2000"
    power = registers.InverterEquipmentRegister.ActivePower
    monkeypatch.setattr(datatypes, "decode", lambda *_: "100")
    with pytest.raises(ValueError, match="numeric register"):
        _decode_range_register(bytes(4), power.value.address, power)


def test_repeated_alarm_opt_in_preserves_throttle_and_can_be_disabled():
    client = DiagnosticDongle(values=build_values())
    now = 100
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    for enabled in (True, True, False):
        collector.enable_diagnostics(alarms=enabled)
        collector.getData()
        assert (collector.diagnostic_sample.alerts is not None) == enabled
        now += 1
    assert client.read_range_calls.count((32008, 32010)) == 1
    assert client.read_range_calls.count((32090, 32090)) == 1


def test_discard_late_cycle_purges_held_strings_alarms_and_energy():
    client = DiagnosticDongle(values=build_values())
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: 10
    )
    c.enable_diagnostics(alarms=True)
    c.getData()
    first = list(client.read_range_calls)
    client.read_range_calls.clear()
    c.discard_sample()
    assert c.diagnostic_sample is None and not c.power_sample_valid
    client.fault = 777
    c.getData()
    assert c.diagnostic_sample.alerts.fault == 777
    assert client.read_range_calls == first


def test_string_evidence_uses_only_original_stamp_through_12_seconds():
    now = 5
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: DiagnosticDongle(values=build_values()),
        time_fn=lambda: now,
    )
    c.getData()
    now = 17
    assert c._blocks.string_timestamp() == 5
    now = 17.001
    assert c._blocks.string_timestamp() is None


def test_timed_out_collector_without_alarms_requires_a_new_live_sample():
    client = DiagnosticDongle(values=build_values())
    c = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: client)
    c.getData()
    assert c.power_sample_valid
    c.discard_sample()
    assert not c.power_sample_valid
    assert c.getData()["/Ac/Power"] == 1800
