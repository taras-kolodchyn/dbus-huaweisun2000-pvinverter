import sys
import types
import pathlib
import logging

import pytest


class _FakeModbusTcpClient:
    def __init__(self, *args, **kwargs):
        self._open = False

    def connect(self):
        self._open = True
        return True

    def close(self):
        self._open = False

    def is_socket_open(self):
        return self._open

    def read_holding_registers(self, *args, **kwargs):  # pragma: no cover - not used
        raise RuntimeError("Fake client should not be used in unit tests")


if "pymodbus" not in sys.modules:
    pymodbus = types.ModuleType("pymodbus")
    client_module = types.ModuleType("pymodbus.client")
    sync_module = types.ModuleType("pymodbus.client.sync")
    sync_module.ModbusTcpClient = _FakeModbusTcpClient
    exceptions_module = types.ModuleType("pymodbus.exceptions")
    exceptions_module.ModbusIOException = Exception
    exceptions_module.ConnectionException = Exception
    client_module.sync = sync_module
    pymodbus.client = client_module
    pymodbus.exceptions = exceptions_module
    sys.modules["pymodbus"] = pymodbus
    sys.modules["pymodbus.client"] = client_module
    sys.modules["pymodbus.client.sync"] = sync_module
    sys.modules["pymodbus.exceptions"] = exceptions_module


# Minimal dbus stub required by the connector module
dbus_stub = types.SimpleNamespace()
sys.modules.setdefault("dbus", dbus_stub)


class _BusConnection(types.SimpleNamespace):
    TYPE_SYSTEM = "system"
    TYPE_SESSION = "session"

    def __new__(cls, *args, **kwargs):
        return super().__new__(cls)


dbus_stub.bus = types.SimpleNamespace(BusConnection=_BusConnection)

dbus_stub.mainloop = types.SimpleNamespace()
sys.modules.setdefault("dbus.mainloop", dbus_stub.mainloop)
dbus_stub.mainloop.glib = types.SimpleNamespace(DBusGMainLoop=object)
sys.modules.setdefault("dbus.mainloop.glib", dbus_stub.mainloop.glib)


# Ensure the src tree is importable
SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

import dbus_huaweisun2000_pvinverter.connector_modbus as cm  # noqa: E402
from dbus_huaweisun2000_pvinverter.sun2000_modbus import datatypes  # noqa: E402
from dbus_huaweisun2000_pvinverter import modbus_groups as groups  # noqa: E402
from dbus_huaweisun2000_pvinverter.sun2000_modbus import registers  # noqa: E402


class FakeSun2000:
    def __init__(self, *, values=None, **_):
        self.values = values or {}
        self._connected = False
        self.connect_calls = 0
        self.read_calls = []
        self.read_range_calls = []

    def connect(self):
        self.connect_calls += 1
        self._connected = True
        return True

    def read(self, register, **_kwargs):
        self.read_calls.append(register)
        return self.values.get(register, 0)

    def read_formatted(self, register):
        return str(self.read(register))


def build_values():
    return {
        registers.InverterEquipmentRegister.DeviceStatus: 0x0200,
        registers.InverterEquipmentRegister.ActivePower: 9000,
        registers.InverterEquipmentRegister.PV1Voltage: 500.0,
        registers.InverterEquipmentRegister.PV1Current: 19.0,
        registers.InverterEquipmentRegister.PhaseACurrent: 10,
        registers.InverterEquipmentRegister.PhaseAVoltage: 230,
        registers.InverterEquipmentRegister.PhaseBCurrent: 10,
        registers.InverterEquipmentRegister.PhaseBVoltage: 230,
        registers.InverterEquipmentRegister.PhaseCCurrent: 10,
        registers.InverterEquipmentRegister.PhaseCVoltage: 230,
        registers.InverterEquipmentRegister.InputPower: 9500,
        registers.InverterEquipmentRegister.MaximumActivePower: 10000,
        registers.InverterEquipmentRegister.AccumulatedEnergyYield: 123.45,
        registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: 12.34,
        registers.InverterEquipmentRegister.DailyEnergyYield: 12.34,
        registers.InverterEquipmentRegister.GridFrequency: 50.0,
        registers.InverterEquipmentRegister.PowerFactor: 0.95,
    }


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


def _build_main_range_payload(values):
    return _build_range_payload(
        groups._MAIN_DATA_RANGE["start"],
        groups._MAIN_DATA_RANGE["end"],
        {
            registers.InverterEquipmentRegister.DeviceStatus: values[
                registers.InverterEquipmentRegister.DeviceStatus
            ],
            registers.InverterEquipmentRegister.InputPower: values[
                registers.InverterEquipmentRegister.InputPower
            ],
            registers.InverterEquipmentRegister.PhaseAVoltage: values[
                registers.InverterEquipmentRegister.PhaseAVoltage
            ],
            registers.InverterEquipmentRegister.PhaseBVoltage: values[
                registers.InverterEquipmentRegister.PhaseBVoltage
            ],
            registers.InverterEquipmentRegister.PhaseCVoltage: values[
                registers.InverterEquipmentRegister.PhaseCVoltage
            ],
            registers.InverterEquipmentRegister.PhaseACurrent: values[
                registers.InverterEquipmentRegister.PhaseACurrent
            ],
            registers.InverterEquipmentRegister.PhaseBCurrent: values[
                registers.InverterEquipmentRegister.PhaseBCurrent
            ],
            registers.InverterEquipmentRegister.PhaseCCurrent: values[
                registers.InverterEquipmentRegister.PhaseCCurrent
            ],
            registers.InverterEquipmentRegister.ActivePower: values[
                registers.InverterEquipmentRegister.ActivePower
            ],
            registers.InverterEquipmentRegister.PowerFactor: values[
                registers.InverterEquipmentRegister.PowerFactor
            ],
            registers.InverterEquipmentRegister.GridFrequency: values[
                registers.InverterEquipmentRegister.GridFrequency
            ],
        },
    )


def _build_pv_input_range_payload(values):
    payload_values = {}
    for (
        _voltage_key,
        _current_key,
        voltage_register,
        current_register,
    ) in groups._PV_STRING_SPECS:
        if voltage_register in values:
            payload_values[voltage_register] = values[voltage_register]
        if current_register in values:
            payload_values[current_register] = values[current_register]

    return _build_range_payload(
        groups._PV_INPUT_DATA_RANGE["start"],
        groups._PV_INPUT_DATA_RANGE["end"],
        payload_values,
    )


def _build_combined_live_range_payload(values):
    payload_values = {}
    for register in groups._MAIN_DATA_RANGE["registers"].values():
        if register in values:
            payload_values[register] = values[register]

    for (
        _voltage_key,
        _current_key,
        voltage_register,
        current_register,
    ) in groups._PV_STRING_SPECS:
        if voltage_register in values:
            payload_values[voltage_register] = values[voltage_register]
        if current_register in values:
            payload_values[current_register] = values[current_register]

    return _build_range_payload(
        groups._LIVE_COMBINED_DATA_RANGE["start"],
        groups._LIVE_COMBINED_DATA_RANGE["end"],
        payload_values,
    )


MAIN_RANGE_KEY = (groups._MAIN_DATA_RANGE["start"], groups._MAIN_DATA_RANGE["end"])
PV_INPUT_RANGE_KEY = (
    groups._PV_INPUT_DATA_RANGE["start"],
    groups._PV_INPUT_DATA_RANGE["end"],
)
COMBINED_LIVE_RANGE_KEY = (
    groups._LIVE_COMBINED_DATA_RANGE["start"],
    groups._LIVE_COMBINED_DATA_RANGE["end"],
)


def _factory_with_values(values):
    def _factory(**_kwargs):
        return FakeSun2000(values=values)

    return _factory


def _encode_register_value(register, value):
    raw = (
        value
        if register.value.gain is None
        else int(round(value * register.value.gain))
    )
    return datatypes.encode(raw, register.value.data_type)


def _build_range_payload(start_address, end_address, values):
    payload = bytearray((end_address - start_address + 1) * 2)
    for register, value in values.items():
        encoded = _encode_register_value(register, value)
        offset = (register.value.address - start_address) * 2
        payload[offset : offset + len(encoded)] = encoded
    return bytes(payload)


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


def test_get_data_prefers_batch_reads_for_contiguous_registers():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class RangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = RangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Three-phase")

    data = collector.getData()

    assert data["/Ac/Power"] == 9000.0
    assert data["/StatusCode"] == 7
    assert data["/Diagnostics/DeviceStatus"] == 512
    assert data["status_message"] == "On-grid"
    assert data["/Dc/Power"] == 9500.0
    assert data["/Ac/MaxPower"] == 10000.0
    assert data["/Ac/Energy/Forward"] == 123.45
    assert data["/Ac/Energy/Today"] == 12340.0
    assert data["/Ac/L1/Frequency"] == 50.0
    assert data["/Pv/V"] == 500.0
    assert data["/Pv/I"] == 19.0
    assert data["/Yield/Power"] == 9500.0
    assert holder["instance"].read_calls == []
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]


@pytest.mark.parametrize(
    "state,expected",
    [
        (0x0000, 8),
        (0xA000, 8),
        (0x0100, 0),
        (0x0201, 7),
        (0x0202, 7),
        (0x0203, 7),
        (0x0300, 10),
        (0x0301, 8),
        (0x0303, 10),
        (0x0308, 8),
        (0x0501, 99),
        (0xFFFF, 99),
    ],
)
def test_device_status_from_single_register(state, expected):
    values = build_values()
    values[registers.InverterEquipmentRegister.DeviceStatus] = state
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )
    data = collector.getData()
    assert data["/StatusCode"] == expected
    assert data["/Diagnostics/DeviceStatus"] == state
    assert data["status_message"] == (
        registers.InverterEquipmentRegister.DeviceStatus.value.mapping.get(
            state, "Unknown status 0xFFFF"
        )
    )


@pytest.mark.parametrize("status_supported", [False, True])
def test_rejected_status_block_preserves_power_and_probes_single_word(status_supported):
    values = build_values()

    class LegacyBlockSun2000(FakeSun2000):
        def read_range(self, start_address, end_address, **_kwargs):
            self.read_range_calls.append((start_address, end_address))
            if end_address == 32089:
                raise cm.inverter.UnsupportedRegisterError(
                    start_address, end_address - start_address + 1, "IllegalAddress"
                )
            return _build_range_payload(
                start_address,
                end_address,
                {
                    reg: val
                    for reg, val in self.values.items()
                    if start_address <= reg.value.address <= end_address
                },
            )

        def read(self, register, **kwargs):
            assert register == registers.InverterEquipmentRegister.DeviceStatus
            assert kwargs["retries"] == 1
            result = super().read(register)
            if not status_supported:
                raise cm.inverter.UnsupportedRegisterError(32089, 1, "IllegalAddress")
            return result

    inv = LegacyBlockSun2000(values=values)
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)
    first = collector.getData()
    values[registers.InverterEquipmentRegister.DeviceStatus] = 0x0300
    second = collector.getData()
    assert first["/Ac/Power"] == second["/Ac/Power"] == 9000.0
    assert inv.read_range_calls.count(MAIN_RANGE_KEY) == 1
    assert inv.read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == 1
    assert (32064, 32085) in inv.read_range_calls
    if status_supported:
        assert first["/StatusCode"] == 7 and second["/StatusCode"] == 10
        assert len(inv.read_calls) == 2
    else:
        assert first["/StatusCode"] == second["/StatusCode"] == 99
        assert second["/Diagnostics/DeviceStatus"] is None
        assert len(inv.read_calls) == 1


def test_get_data_falls_back_to_single_reads_when_batching_unavailable():
    values = build_values()

    class NoRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            raise RuntimeError("range reads unsupported")

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = NoRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    data = collector.getData()

    assert data["/Ac/Power"] == 9000.0
    assert data["/Ac/Energy/Today"] == 12340.0
    assert (
        registers.InverterEquipmentRegister.ActivePower in holder["instance"].read_calls
    )
    assert (
        registers.InverterEquipmentRegister.PowerFactor in holder["instance"].read_calls
    )


@pytest.mark.parametrize("permanent", [False, True])
def test_get_data_falls_back_to_separate_live_ranges_when_combined_read_fails(
    permanent,
):
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class CombinedReadFallbackSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) == COMBINED_LIVE_RANGE_KEY:
                if permanent:
                    raise cm.inverter.UnsupportedRegisterError(
                        start_address, end - start_address + 1, "IllegalAddress"
                    )
                raise RuntimeError("combined range temporarily unavailable")
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = CombinedReadFallbackSun2000(values=values)
        return holder["instance"]

    now = 0.0
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now,
    )
    collector.set_phase_type("Single-phase")

    data = collector.getData()

    assert data["/StatusCode"] == 7
    assert data["/Ac/Power"] == 9000.0
    assert data["/Pv/V"] == 500.0
    assert data["/Pv/I"] == 19.0
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        MAIN_RANGE_KEY,
        PV_INPUT_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]
    now = 60.0
    assert collector.getData()["/StatusCode"] == 7
    assert holder["instance"].read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == (
        1 if permanent else 2
    )
    assert holder["instance"].read_calls == []


def test_invalid_modbus_reply_aborts_live_cycle_without_single_reads():
    class InvalidReplySun2000(FakeSun2000):
        def read_range(self, start_address, **kwargs):
            raise cm.inverter.InvalidResponseError("stale response")

    inv = InvalidReplySun2000(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)
    with pytest.raises(cm.inverter.InvalidResponseError):
        collector.getData()
    assert inv.read_calls == []


def test_get_data_disables_unsupported_optional_daily_realtime_range(caplog):
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
    }

    class OptionalRealtimeUnsupportedSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) == (40562, 40563):
                raise cm.inverter.UnsupportedRegisterError(
                    start_address,
                    end - start_address + 1,
                    "IllegalAddress",
                )
            return batch_payloads[(start_address, end)]

        def read(self, register):
            if register == registers.InverterEquipmentRegister.DailyEnergyYieldRealtime:
                raise AssertionError(
                    "Collector should stop probing the unsupported realtime register"
                )
            return super().read(register)

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = OptionalRealtimeUnsupportedSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    with caplog.at_level(logging.INFO, logger=cm.LOG.name):
        first = collector.getData()
        second = collector.getData()

    assert first["/Ac/Energy/Today"] == 12340.0
    assert second["/Ac/Energy/Today"] == 12340.0
    assert holder["instance"].read_range_calls.count((40562, 40563)) == 1
    assert any(
        "Disabling optional Modbus range 40562-40563" in record.message
        for record in caplog.records
    )


def test_get_data_reuses_cached_auxiliary_ranges_between_refresh_windows():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class CachedRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 5.0
    second = collector.getData()

    assert first["/Ac/Energy/Today"] == 12340.0
    assert second["/Ac/Energy/Today"] == 12340.0
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
    ]


def test_get_data_reuses_cached_pv_input_values_after_transient_range_failure():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class FlakyPvRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._pv_reads = 0

        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            if (start_address, end) == PV_INPUT_RANGE_KEY:
                self._pv_reads += 1
                if self._pv_reads > 1:
                    raise RuntimeError("temporary PV read failure")
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = FlakyPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 1.0
    second = collector.getData()

    assert first["/Pv/V"] == 500.0
    assert first["/Pv/I"] == 19.0
    assert second["/Pv/V"] == 500.0
    assert second["/Pv/I"] == 19.0
    assert holder["instance"].read_range_calls[0] == (
        *COMBINED_LIVE_RANGE_KEY,
        None,
        None,
    )
    assert (*PV_INPUT_RANGE_KEY, None, None) not in holder["instance"].read_range_calls
    assert (*PV_INPUT_RANGE_KEY, 1, 0) not in holder["instance"].read_range_calls


def test_get_data_reuses_cached_pv_input_values_within_refresh_window():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class CachedPvRangeSun2000(FakeSun2000):
        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 1.0
    second = collector.getData()

    assert first["/Pv/V"] == 500.0
    assert second["/Pv/V"] == 500.0
    assert (
        holder["instance"].read_range_calls.count(
            (*COMBINED_LIVE_RANGE_KEY, None, None)
        )
        == 1
    )
    assert (
        holder["instance"].read_range_calls.count((*PV_INPUT_RANGE_KEY, None, None))
        == 0
    )


def test_get_data_refreshes_cached_pv_input_values_after_interval():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class RefreshingPvRangeSun2000(FakeSun2000):
        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = RefreshingPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 3.0
    collector.getData()

    assert (
        holder["instance"].read_range_calls.count(
            (*COMBINED_LIVE_RANGE_KEY, None, None)
        )
        == 1
    )
    assert (*COMBINED_LIVE_RANGE_KEY, 1, 0) in holder["instance"].read_range_calls


def test_get_data_refreshes_cached_energy_ranges_after_interval():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class CachedRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 11.0
    collector.getData()

    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]


def test_cached_auxiliary_refresh_uses_single_attempt_transport_policy():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class RetryAwareRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.read_range_calls = []

        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = RetryAwareRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 11.0
    collector.getData()

    assert holder["instance"].read_range_calls == [
        (*COMBINED_LIVE_RANGE_KEY, None, None),
        (30075, 30076, None, None),
        (32106, 32107, None, None),
        (32114, 32115, None, None),
        (40562, 40563, None, None),
        (*COMBINED_LIVE_RANGE_KEY, 1, 0),
        (32106, 32107, 1, 0),
        (32114, 32115, 1, 0),
        (40562, 40563, 1, 0),
    ]


def test_get_data_refreshes_main_power_range_every_cycle():
    first_values = build_values()
    second_values = build_values()
    first_energy_forward = first_values[
        registers.InverterEquipmentRegister.AccumulatedEnergyYield
    ]
    first_daily_energy = first_values[
        registers.InverterEquipmentRegister.DailyEnergyYield
    ]
    first_daily_energy_realtime = first_values[
        registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
    ]
    first_values[registers.InverterEquipmentRegister.ActivePower] = 900.0
    first_values[registers.InverterEquipmentRegister.InputPower] = 950.0
    second_values[registers.InverterEquipmentRegister.ActivePower] = 1200.0
    second_values[registers.InverterEquipmentRegister.InputPower] = 1300.0
    second_values[registers.InverterEquipmentRegister.DeviceStatus] = 0x0201

    auxiliary_payloads = {
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(first_values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(first_values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: first_values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: (
                    first_energy_forward
                ),
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: (
                    first_daily_energy
                ),
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: (
                    first_daily_energy_realtime
                ),
            },
        ),
    }

    main_payloads = [
        _build_main_range_payload(first_values),
        _build_main_range_payload(second_values),
    ]
    combined_payloads = [
        _build_combined_live_range_payload(first_values),
        _build_combined_live_range_payload(second_values),
    ]

    class DynamicMainRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._main_reads = 0

        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) in (MAIN_RANGE_KEY, COMBINED_LIVE_RANGE_KEY):
                payloads = (
                    main_payloads
                    if (start_address, end) == MAIN_RANGE_KEY
                    else combined_payloads
                )
                payload = payloads[min(self._main_reads, len(payloads) - 1)]
                self._main_reads += 1
                return payload
            return auxiliary_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = DynamicMainRangeSun2000(values=first_values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 5.0
    second = collector.getData()

    assert first["/Ac/Power"] == 900.0
    assert first["/Dc/Power"] == 950.0
    assert second["/Ac/Power"] == 1200.0
    assert second["/Dc/Power"] == 1300.0
    assert first["/Diagnostics/DeviceStatus"] == 0x0200
    assert second["/Diagnostics/DeviceStatus"] == 0x0201
    assert second["status_message"] == "Grid connection: power limited"
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
    ]


def test_get_data_recovers_after_initial_connection_flap():
    values = build_values()
    batch_payloads = {
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class FlakyConnectSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._connect_attempts = 0

        def connect(self):
            self._connect_attempts += 1
            self.connect_calls += 1
            self._connected = self._connect_attempts > 1
            return self._connected

        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = FlakyConnectSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    second = collector.getData()

    assert first is None
    assert second["/Ac/Power"] == 9000.0
    assert second["/Pv/V"] == 500.0
    assert holder["instance"].connect_calls == 2


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "invalid"])
def test_invalid_live_power_cannot_arm_shadow_or_probe(bad):
    values = build_values()
    values[registers.InverterEquipmentRegister.ActivePower] = bad
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: FakeSun2000(values=values)
    )
    assert collector.getData()["/Ac/Power"] == 0
    assert collector.power_sample_valid is False


@pytest.mark.parametrize(
    "name",
    [
        "DeviceStatus",
        "DailyEnergyYieldRealtime",
        "DailyEnergyYield",
        "PV1Current",
        "PV1Voltage",
    ],
)
def test_desynchronization_late_in_cycle_invalidates_previous_sample(name):
    class BrokenSocket(FakeSun2000):
        fail = False

        def read(self, register, **kwargs):
            if self.fail:
                if register.name == name:
                    raise cm.inverter.InvalidResponseError("mismatched transaction")
                if (
                    name == "DailyEnergyYield"
                    and register.name == "DailyEnergyYieldRealtime"
                ):
                    return None
            return super().read(register, **kwargs)

    client = BrokenSocket(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    assert collector.getData()["/Ac/Power"] == 9000
    assert collector.power_sample_valid
    client.fail = True
    with pytest.raises(cm.inverter.InvalidResponseError):
        collector.getData()
    assert collector.power_sample_valid is False
    client.fail = False
    assert collector.getData()["/Ac/Power"] == 9000
    assert collector.power_sample_valid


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


def test_rejected_legacy_power_block_is_not_a_valid_sample():
    class Rejected(FakeSun2000):
        def read_range(self, start, end_address, **kwargs):
            raise cm.inverter.UnsupportedRegisterError(start, end_address, None)

    collector = cm.ModbusDataCollector2000Delux(inverter_factory=Rejected)
    for _ in range(2):
        with pytest.raises(cm.inverter.UnsupportedRegisterError):
            collector.getData()
        assert collector.power_sample_valid is False


def test_truncated_group_retries_missing_members_using_individual_reads():
    class Partial(FakeSun2000):
        def read_range(self, start, end_address, **kwargs):
            if start == 32016:
                raise cm.inverter.UnsupportedRegisterError(start, end_address, None)
            return b"\x00\x00"

    client = Partial(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    data = collector.getData()
    assert data["/Ac/Power"] == 9000
    assert data["/Pv/V"] is None
    assert registers.InverterEquipmentRegister.PV1Voltage not in client.read_calls
    assert registers.InverterEquipmentRegister.ActivePower in client.read_calls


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


def test_auxiliary_cache_refreshes_at_exact_deadline_and_retries_after_failure():
    class Auxiliary(FakeSun2000):
        attempts = 0

        def read_range(self, start, end_address, **kwargs):
            if start != 32106:
                raise TimeoutError("fall back")
            self.attempts += 1
            if self.attempts == 2:
                raise TimeoutError("missed refresh")
            return (100 * self.attempts).to_bytes(4, "big")

    client = Auxiliary(values=build_values())
    now = 10
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: client, time_fn=lambda: now
    )
    for now, energy, attempts in [(10, 1, 1), (19.99, 1, 1), (20, 1, 2), (20.01, 3, 3)]:
        assert collector.getData()["/Ac/Energy/Forward"] == energy
        assert client.attempts == attempts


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


class DiagnosticDongle(FakeSun2000):
    failed = False
    invalid = False
    errors = (128, 4, 64)
    fault = 2062

    def read_range(self, start, quantity=0, end_address=0, **kwargs):
        import struct

        end = end_address or start + quantity - 1
        self.read_range_calls.append((start, end))
        if start in (32008, 32090):
            if self.invalid:
                raise cm.inverter.InvalidResponseError("bad unit")
            if self.failed:
                raise TimeoutError("busy")
            return (
                struct.pack(">HHH", *self.errors)
                if start == 32008
                else struct.pack(">H", self.fault)
            )
        if start in (32016, 32064):
            block = bytearray(2 * (end - start + 1))
            for reg, raw in {
                32016: 4200,
                32017: 500,
                32080: 0,
                32081: 1800,
                32086: 9625,
                32087: 432,
                32088: 2500,
                32089: 512,
            }.items():
                if start <= reg <= end:
                    struct.pack_into(">H", block, (reg - start) * 2, raw)
            return bytes(block)
        return bytes((end - start + 1) * 2)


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
    c.getData()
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


def test_cached_groups_are_isolated_and_empty_refresh_cannot_extend_freshness():
    from dbus_huaweisun2000_pvinverter.modbus_groups import GroupCache

    group = dict(start=10, end=11, refresh_interval_s=5, registers={})
    now = 100
    cache = GroupCache(lambda: now)
    other = GroupCache(lambda: now)
    sample = {"watts": 2300}
    cache.store(group, sample)
    sample["watts"] = 0
    assert other.lookup(group) is None
    assert cache.lookup(group) == {"watts": 2300}
    now += 4
    cache.store(group, {})
    assert cache.fresh(group, cache.lookup(group))
    assert not cache.fresh(group, None)
    now += 1
    assert not cache.fresh(group, cache.lookup(group))
    assert cache.stamp(group, 0) == 100


def test_clock_regression_never_reuses_future_block_as_fresh():
    client = DiagnosticDongle(values=build_values())
    now = 100
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    collector.getData()
    now -= 1
    collector.getData()
    assert client.read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == 2
    assert client.read_range_calls.count((30075, 30076)) == 2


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
