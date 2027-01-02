"""SUN2000 block definitions, single-field decoding and per-inverter freshness."""

from collections.abc import Callable
from typing import NotRequired, TypedDict

from . import config
from .sun2000_modbus import datatypes, registers

Register = registers.InverterEquipmentRegister
Batch = dict[str, datatypes.Value]


class ReadGroup(TypedDict):
    start: int
    end: int
    registers: dict[str, Register]
    refresh_interval_s: NotRequired[float]
    optional_key: NotRequired[str]


class IdentityField(TypedDict):
    name: str
    register: Register
    default: str | int
    formatted: NotRequired[bool]


StringSpec = tuple[str, str, Register, Register]


def _build_pv_string_specs() -> tuple[tuple[StringSpec, ...], dict[str, Register]]:
    specs = []
    range_registers = {}
    for index in range(1, 25):
        voltage_register = getattr(
            registers.InverterEquipmentRegister, f"PV{index}Voltage"
        )
        current_register = getattr(
            registers.InverterEquipmentRegister, f"PV{index}Current"
        )
        voltage_key = f"_pv{index}_voltage"
        current_key = f"_pv{index}_current"
        range_registers[voltage_key] = voltage_register
        range_registers[current_key] = current_register
        specs.append((voltage_key, current_key, voltage_register, current_register))
    return tuple(specs), range_registers


_PV_STRING_SPECS, _PV_RANGE_REGISTERS = _build_pv_string_specs()
_LEGACY_MAIN_DATA_RANGE: ReadGroup = {
    "start": 32064,
    "end": 32085,
    "registers": {
        "/Dc/Power": registers.InverterEquipmentRegister.InputPower,
        "/Ac/L1/Voltage": registers.InverterEquipmentRegister.PhaseAVoltage,
        "/Ac/L2/Voltage": registers.InverterEquipmentRegister.PhaseBVoltage,
        "/Ac/L3/Voltage": registers.InverterEquipmentRegister.PhaseCVoltage,
        "/Ac/L1/Current": registers.InverterEquipmentRegister.PhaseACurrent,
        "/Ac/L2/Current": registers.InverterEquipmentRegister.PhaseBCurrent,
        "/Ac/L3/Current": registers.InverterEquipmentRegister.PhaseCCurrent,
        "/Ac/Power": registers.InverterEquipmentRegister.ActivePower,
        "_power_factor": registers.InverterEquipmentRegister.PowerFactor,
        "_grid_frequency": registers.InverterEquipmentRegister.GridFrequency,
    },
}
_DEVICE_STATUS = registers.InverterEquipmentRegister.DeviceStatus
_MAIN_DATA_RANGE: ReadGroup = {
    "start": _LEGACY_MAIN_DATA_RANGE["start"],
    "end": _DEVICE_STATUS.value.address,
    "registers": {
        **_LEGACY_MAIN_DATA_RANGE["registers"],
        "_device_status": _DEVICE_STATUS,
        "_efficiency": Register.Efficiency,
        "_temperature": Register.InternalTemperature,
        "_resistance": Register.InsulationResistance,
    },
}
_PV_INPUT_DATA_RANGE: ReadGroup = {
    "start": 32016,
    "end": 32063,
    "optional_key": "_pv_inputs",
    "refresh_interval_s": config.PV_INPUT_REFRESH_INTERVAL_S,
    "registers": _PV_RANGE_REGISTERS,
}
_LIVE_COMBINED_DATA_RANGE = {
    "start": _PV_INPUT_DATA_RANGE["start"],
    "end": _MAIN_DATA_RANGE["end"],
}
_AUXILIARY_DATA_RANGES: tuple[ReadGroup, ...] = (
    {
        "start": 30075,
        "end": 30076,
        "refresh_interval_s": 3600.0,
        "registers": {
            "/Ac/MaxPower": registers.InverterEquipmentRegister.MaximumActivePower,
        },
    },
    {
        "start": 32106,
        "end": 32107,
        "refresh_interval_s": 10.0,
        "registers": {
            "_energy_forward": (
                registers.InverterEquipmentRegister.AccumulatedEnergyYield
            ),
        },
    },
    {
        "start": 32114,
        "end": 32115,
        "refresh_interval_s": 10.0,
        "registers": {
            "_daily_energy_legacy": (
                registers.InverterEquipmentRegister.DailyEnergyYield
            ),
        },
    },
    {
        "start": 40562,
        "end": 40563,
        "refresh_interval_s": 10.0,
        "optional_key": "_daily_energy_realtime",
        "registers": {
            "_daily_energy_realtime": (
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
            ),
        },
    },
)
_STATIC_DATA_SPECS: tuple[IdentityField, ...] = (
    {
        "name": "Model",
        "register": registers.InverterEquipmentRegister.Model,
        "default": "unknown",
        "formatted": True,
    },
    {
        "name": "SN",
        "register": registers.InverterEquipmentRegister.SN,
        "default": "unknown",
    },
    {
        "name": "PN",
        "register": registers.InverterEquipmentRegister.PN,
        "default": "unknown",
    },
    {
        "name": "ModelID",
        "register": registers.InverterEquipmentRegister.ModelID,
        "default": 0,
    },
    {
        "name": "FirmwareVersion",
        "register": registers.InverterEquipmentRegister.FirmwareVersion,
        "default": "unknown",
        "formatted": True,
    },
    {
        "name": "SoftwareVersion",
        "register": registers.InverterEquipmentRegister.SoftwareVersion,
        "default": "unknown",
    },
    {
        "name": "HardwareVersion",
        "register": registers.InverterEquipmentRegister.HardwareVersion,
        "default": "unknown",
    },
    {
        "name": "NumberOfPVStrings",
        "register": registers.InverterEquipmentRegister.NumberOfPVStrings,
        "default": 0,
    },
    {
        "name": "NumberOfMPPTrackers",
        "register": registers.InverterEquipmentRegister.NumberOfMPPTrackers,
        "default": 0,
    },
)


def _decode_range_register(
    payload: bytes, start_address: int, register: Register
) -> datatypes.Value:
    offset = (register.value.address - start_address) * 2
    length = register.value.quantity * 2
    if offset < 0 or offset + length > len(payload):
        raise ValueError("register outside returned range")
    raw_value = datatypes.decode(
        payload[offset : offset + length],
        register.value.data_type,
    )
    return datatypes.apply_gain(raw_value, register.value.gain)


class GroupCache:
    """A failed refresh never advances a block timestamp."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._values: dict[tuple[int, int], Batch] = {}
        self._timestamps: dict[tuple[int, int], float] = {}

    def lookup(self, group: ReadGroup) -> Batch | None:
        return self._values.get(self.key(group))

    def stamp(self, group: ReadGroup, default: float) -> float:
        return self._timestamps.get(self.key(group), default)

    @staticmethod
    def key(group: ReadGroup) -> tuple[int, int]:
        return (group["start"], group["end"])

    def fresh(self, group: ReadGroup, cached_values: Batch | None) -> bool:
        refresh_interval = group.get("refresh_interval_s")
        if refresh_interval is None or cached_values is None:
            return False

        updated_at = self._timestamps.get(self.key(group))
        return (
            updated_at is not None
            and 0 <= self._clock() - updated_at < refresh_interval
        )

    def store(self, group: ReadGroup, values: Batch) -> None:
        if group.get("refresh_interval_s") is None or not values:
            return

        cache_key = self.key(group)
        self._values[cache_key] = dict(values)
        self._timestamps[cache_key] = self._clock()
