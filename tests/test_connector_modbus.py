"""Connector modbus and data validity."""

import logging
import pytest
from driver_lab.measurements import (
    FakeSun2000,
    _factory_with_values,
    build_values,
    cm,
    datatypes,
    registers,
)


def test_missing_rating_keeps_legacy_display_default_but_disables_shadow_estimates():
    values = build_values()
    values[registers.InverterEquipmentRegister.MaximumActivePower] = None
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: FakeSun2000(values=values),
    )
    assert collector.getData()["/Ac/MaxPower"] == 20000
    assert getattr(collector, "power_sample_valid", None) is False
    values[registers.InverterEquipmentRegister.MaximumActivePower] = 20000
    assert collector.getData()["/Ac/MaxPower"] == 20000
    assert collector.power_sample_valid is True


def test_energy_distribution_updates_with_phase_type():
    values = build_values()
    factory = _factory_with_values(values)
    collector = cm.ModbusDataCollector2000Delux(
        host="1.2.3.4",
        inverter_factory=factory,
        power_correction_factor=1.0,
    )

    collector.set_phase_type("Three-phase")
    data_three = collector.getData()
    assert data_three["/Ac/Energy/Forward"] == 123.45
    assert data_three["/Ac/L1/Energy/Forward"] == round(123.45 / 3.0, 2)
    assert data_three["/Ac/L2/Energy/Forward"] == round(123.45 / 3.0, 2)
    assert data_three["/Ac/L3/Energy/Forward"] == round(123.45 / 3.0, 2)
    assert data_three["/Ac/Energy/Today"] == round(12.34 * 1000.0, 1)
    assert data_three["/Ac/L1/Energy/Today"] == round((12.34 * 1000.0) / 3.0, 1)
    assert data_three["/Ac/Voltage"] == 230.0
    assert data_three["/Ac/Current"] == round(10 + 10 + 10, 1)

    collector.set_phase_type("Single-phase")
    data_single = collector.getData()
    assert data_single["/Ac/L1/Energy/Forward"] == round(123.45, 2)
    assert data_single["/Ac/L2/Energy/Forward"] == 0.0
    assert data_single["/Ac/L3/Energy/Forward"] == 0.0
    assert data_single["/Ac/Energy/Today"] == round(12.34 * 1000.0, 1)
    assert data_single["/Ac/L1/Energy/Today"] == round(12.34 * 1000.0, 1)
    assert data_single["/Ac/Voltage"] == 230.0
    assert data_single["/Ac/Current"] == 30.0


def test_connector_handles_unexpected_register_missing():
    values = {
        registers.InverterEquipmentRegister.ActivePower: 100,
        registers.InverterEquipmentRegister.PhaseACurrent: 1,
        registers.InverterEquipmentRegister.PhaseAVoltage: 230,
        registers.InverterEquipmentRegister.InputPower: 110,
        registers.InverterEquipmentRegister.MaximumActivePower: 200,
        registers.InverterEquipmentRegister.AccumulatedEnergyYield: 9.0,
        registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: 9.0,
        registers.InverterEquipmentRegister.GridFrequency: 50.0,
        registers.InverterEquipmentRegister.PowerFactor: 1.0,
    }
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )
    collector.set_phase_type(None)
    data = collector.getData()
    assert data["/Ac/Power"] == 100.0
    assert data["/Ac/L1/Energy/Forward"] == round(9.0, 2)
    assert data["/Ac/L2/Energy/Forward"] == 0.0
    assert data["/Ac/L3/Energy/Forward"] == 0.0
    assert data["/Ac/Energy/Today"] == round(9.0 * 1000.0, 1)
    assert data["/Ac/Voltage"] == 230.0
    assert data["/Ac/Current"] == 1.0


def test_connector_derives_pv_metrics_from_weighted_string_inputs():
    values = build_values()
    values[registers.InverterEquipmentRegister.InputPower] = 4060.0
    values[registers.InverterEquipmentRegister.PV1Voltage] = 500.0
    values[registers.InverterEquipmentRegister.PV1Current] = 5.0
    values[registers.InverterEquipmentRegister.PV2Voltage] = 520.0
    values[registers.InverterEquipmentRegister.PV2Current] = 3.0

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )
    collector.set_phase_type("Three-phase")

    data = collector.getData()

    assert data["/Pv/V"] == 507.5
    assert data["/Pv/I"] == 8.0
    assert data["/Yield/Power"] == 4060.0
    assert data["/Dc/0/Voltage"] == 507.5
    assert data["/Dc/0/Current"] == 8.0


def test_connector_derives_pv_current_from_power_when_string_currents_are_zero():
    values = build_values()
    values[registers.InverterEquipmentRegister.InputPower] = 1050.0
    values[registers.InverterEquipmentRegister.PV1Voltage] = 510.0
    values[registers.InverterEquipmentRegister.PV1Current] = 0.0
    values[registers.InverterEquipmentRegister.PV2Voltage] = 540.0
    values[registers.InverterEquipmentRegister.PV2Current] = 0.0

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )
    collector.set_phase_type("Single-phase")

    data = collector.getData()

    assert data["/Pv/V"] == 525.0
    assert data["/Pv/I"] == 2.0
    assert data["/Dc/0/Voltage"] == 525.0
    assert data["/Dc/0/Current"] == 2.0


def test_daily_energy_falls_back_to_legacy_register():
    values = {
        registers.InverterEquipmentRegister.AccumulatedEnergyYield: 50.0,
        registers.InverterEquipmentRegister.DailyEnergyYield: 5.0,
        registers.InverterEquipmentRegister.GridFrequency: 50.0,
        registers.InverterEquipmentRegister.PhaseACurrent: 2.0,
        registers.InverterEquipmentRegister.PhaseAVoltage: 230,
        registers.InverterEquipmentRegister.PowerFactor: 1.0,
    }

    class LegacySun2000(FakeSun2000):
        def read(self, register):
            if register == registers.InverterEquipmentRegister.DailyEnergyYieldRealtime:
                raise RuntimeError("unsupported register")
            return super().read(register)

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: LegacySun2000(values=values)
    )
    collector.set_phase_type("Single-phase")
    data = collector.getData()
    assert data["/Ac/Energy/Today"] == round(5.0 * 1000.0, 1)


def test_infer_phase_type_handles_common_huawei_suffixes():
    assert cm.infer_phase_type("SUN2000-3KTL-L1") == cm.PHASE_TYPE_SINGLE
    assert cm.infer_phase_type("SUN2000-6KTL-L1") == cm.PHASE_TYPE_SINGLE
    assert cm.infer_phase_type("SUN2000-8KTL-M1") == cm.PHASE_TYPE_THREE
    assert cm.infer_phase_type("SUN2000-30KTL-M3") == cm.PHASE_TYPE_THREE
    assert cm.infer_phase_type("SUN2000-17KTL-M5") == cm.PHASE_TYPE_THREE


def test_infer_phase_type_allows_manual_override():
    assert (
        cm.infer_phase_type("SUN2000-3KTL-L1", override="three-phase")
        == cm.PHASE_TYPE_THREE
    )
    assert (
        cm.infer_phase_type("SUN2000-30KTL-M3", override="single-phase")
        == cm.PHASE_TYPE_SINGLE
    )


def test_infer_phase_type_returns_unknown_for_unmapped_model():
    assert cm.infer_phase_type("SUN2000-FOO") == cm.PHASE_TYPE_UNKNOWN
    assert cm.infer_phase_type("") == cm.PHASE_TYPE_UNKNOWN


def test_get_static_data_uses_detected_phase_type_and_override():
    values = {
        registers.InverterEquipmentRegister.Model: "SUN2000-3KTL-L1",
        registers.InverterEquipmentRegister.ModelID: 101,
        registers.InverterEquipmentRegister.SN: "SN123",
        registers.InverterEquipmentRegister.PN: "PN123",
    }
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )

    staticdata = collector.getStaticData()
    assert staticdata["Model"] == "SUN2000-3KTL-L1"
    assert staticdata["PhaseType"] == cm.PHASE_TYPE_SINGLE

    override_staticdata = collector.getStaticData(phase_type_override="Three-phase")
    assert override_staticdata["PhaseType"] == cm.PHASE_TYPE_THREE


def test_invalid_static_reply_restarts_discovery_instead_of_using_defaults():
    class DelayedReply(FakeSun2000):
        stale = True

        def read_formatted(self, register):
            if self.stale:
                self.stale = False
                raise cm.inverter.InvalidResponseError("wrong unit")
            return super().read_formatted(register)

    inv = DelayedReply(
        values={registers.InverterEquipmentRegister.Model: "SUN2000-3KTL-L1"}
    )
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)
    assert collector.getStaticData() is None
    assert collector.getStaticData()["PhaseType"] == cm.PHASE_TYPE_SINGLE


def test_get_static_data_uses_typed_fallbacks_for_missing_fields(caplog):
    class FailingStaticSun2000(FakeSun2000):
        def read(self, register):
            if register in {
                registers.InverterEquipmentRegister.SN,
                registers.InverterEquipmentRegister.PN,
                registers.InverterEquipmentRegister.ModelID,
                registers.InverterEquipmentRegister.SoftwareVersion,
                registers.InverterEquipmentRegister.HardwareVersion,
                registers.InverterEquipmentRegister.NumberOfPVStrings,
                registers.InverterEquipmentRegister.NumberOfMPPTrackers,
            }:
                raise RuntimeError(f"missing {register.name}")
            return super().read(register)

        def read_formatted(self, register):
            if register in {
                registers.InverterEquipmentRegister.Model,
                registers.InverterEquipmentRegister.FirmwareVersion,
            }:
                raise RuntimeError(f"missing {register.name}")
            return super().read_formatted(register)

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: FailingStaticSun2000(values={})
    )

    with caplog.at_level(logging.WARNING, logger=cm.LOG.name):
        staticdata = collector.getStaticData()

    assert staticdata["Model"] == "unknown"
    assert staticdata["SN"] == "unknown"
    assert staticdata["PN"] == "unknown"
    assert staticdata["FirmwareVersion"] == "unknown"
    assert staticdata["SoftwareVersion"] == "unknown"
    assert staticdata["HardwareVersion"] == "unknown"
    assert staticdata["ModelID"] == 0
    assert staticdata["NumberOfPVStrings"] == 0
    assert staticdata["NumberOfMPPTrackers"] == 0
    assert staticdata["PhaseType"] == cm.PHASE_TYPE_UNKNOWN
    assert any("Could not read ModelID" in record.message for record in caplog.records)


@pytest.mark.parametrize("current,expected", [(4, 4.0), (None, None)])
def test_dc_current_uses_string_current_if_dc_power_unavailable(current, expected):
    from dbus_huaweisun2000_pvinverter.pv_metrics import pv_summary

    result = pv_summary([(430, current), (0, 10), (None, None)], None)
    assert result["/Pv/V"] == 430
    assert result["/Pv/I"] == expected
    assert result["/Dc/0/Current"] == expected
    assert result["/Yield/Power"] is None


def test_optional_string_and_daily_failures_do_not_zero_missing_energy():
    r = registers.InverterEquipmentRegister

    class Missing(FakeSun2000):
        def read(self, register, **kwargs):
            if register in (r.PV1Current, r.PV1Voltage, r.DailyEnergyYield):
                raise TimeoutError("unavailable")
            if register == r.DailyEnergyYieldRealtime:
                raise cm.inverter.UnsupportedRegisterError(40562, 40563, None)
            return super().read(register, **kwargs)

    client = Missing(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    for _ in range(2):
        data = collector.getData()
        assert data["/Ac/Power"] == 9000
        assert data["/Pv/V"] is None
        assert data["/Ac/Energy/Forward"] == 123.45
        for phase in ("", "L1/", "L2/", "L3/"):
            assert data[f"/Ac/{phase}Energy/Today"] is None


@pytest.mark.parametrize("override", ["AUTO", "wrong", ""])
def test_unrecognized_override_still_detects_ktl(override):
    assert cm.infer_phase_type("SUN2000-10KTL", override) == "Three-phase"


def test_codec_bitfields_preserve_leading_zeroes_and_wire_order():
    kind = datatypes.DataType
    assert datatypes.decode(b"\x00\x81", kind.BITFIELD16) == "0000000010000001"
    assert (
        datatypes.decode(b"\x00\x00\x01\x00", kind.BITFIELD32) == "0" * 23 + "100000000"
    )
    assert datatypes.decode(b"\x00abc\xff\x00", kind.STRING) == "abc\ufffd"
    assert datatypes.decode(b"\x01\x02", kind.MULTIDATA) == b"\x01\x02"
    assert datatypes.encode(b"\x01\x02", kind.MULTIDATA) == b"\x01\x02"
    with pytest.raises(ValueError):
        datatypes.encode(b"\x01", kind.MULTIDATA)
    with pytest.raises(ValueError):
        datatypes.encode("M3", kind.STRING)
    with pytest.raises(ValueError):
        datatypes.decode(b"", None)


@pytest.mark.parametrize("phase,voltage", [("Single-phase", 220), ("Three-phase", 230)])
def test_unequal_phases_apply_voltage_and_correction_individually(phase, voltage):
    r = registers.InverterEquipmentRegister
    values = build_values()
    values.update(
        {
            r.PhaseAVoltage: 220,
            r.PhaseCVoltage: 240,
            r.PhaseACurrent: 1,
            r.PhaseBCurrent: 2,
            r.PhaseCCurrent: 3,
            r.PowerFactor: 0.8,
        }
    )
    client = FakeSun2000(values=values)
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: client, power_correction_factor=0.5
    )
    collector.set_phase_type(phase)
    sample = collector.getData()
    assert sample["/Ac/Voltage"] == voltage
    assert [sample[f"/Ac/L{i}/Power"] for i in (1, 2, 3)] == pytest.approx(
        [88, 184, 288]
    )
    assert sample["/Ac/Current"] == 6


def test_missing_daily_counters_stay_unknown_on_reconnect():
    r = registers.InverterEquipmentRegister
    client = FakeSun2000(
        values={
            **build_values(),
            r.DailyEnergyYield: None,
            r.DailyEnergyYieldRealtime: None,
        }
    )
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    client.connect = lambda: False
    assert collector.getStaticData() is None
    client.connect = lambda: True
    assert collector.getData()["/Ac/Energy/Today"] is None


def test_invalid_response_cannot_be_hidden_by_previously_cached_energy():
    class Desynced(FakeSun2000):
        value = 100

        def read_range(self, start, end_address, **kwargs):
            if start != 32106:
                raise TimeoutError("fall back")
            if self.value is None:
                raise cm.inverter.InvalidResponseError("transaction mismatch")
            return self.value.to_bytes(4, "big")

    client = Desynced(values=build_values())
    now = 10
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: client, time_fn=lambda: now
    )
    assert collector.getData()["/Ac/Energy/Forward"] == 1
    now = 20
    client.value = None
    with pytest.raises(cm.inverter.InvalidResponseError):
        collector.getData()
    assert not collector.power_sample_valid
    client.value = 200
    assert collector.getData()["/Ac/Energy/Forward"] == 2
    assert collector.power_sample_valid
