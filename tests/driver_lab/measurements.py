"""Read-only in-memory dongles and encoded FC03 measurement builders."""

from dbus_huaweisun2000_pvinverter import (
    connector_modbus as cm,
    modbus_groups as groups,
)
from dbus_huaweisun2000_pvinverter.sun2000_modbus import datatypes, registers


class FakeSun2000:
    connection_key = ("lab.invalid", 502, 7, object())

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
