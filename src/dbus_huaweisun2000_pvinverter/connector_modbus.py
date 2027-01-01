"""Collect read-only SUN2000 samples with block and register fallbacks."""

from __future__ import annotations

import logging
import math
import struct
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, NotRequired, TypedDict

from . import config
from .pv_diagnostics import Alerts, Sample
from .metrics import DIRECT_REGISTER_METRICS
from .pv_metrics import Measurement, ac_summary, energy_summary, pv_summary
from .sun2000_modbus import datatypes, inverter, registers

LOG = logging.getLogger(__name__)

PHASE_TYPE_SINGLE = "Single-phase"
PHASE_TYPE_THREE = "Three-phase"
PHASE_TYPE_UNKNOWN = "Unknown"

_SINGLE_PHASE_MODEL_MARKERS = ("-L1",)
_THREE_PHASE_MODEL_MARKERS = ("-M0", "-M1", "-M2", "-M3", "-M5", "-MB0", "-MAP0")


Register = registers.InverterEquipmentRegister
Batch = dict[str, Any]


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


def normalize_phase_type(value: object) -> str | None:
    if value is None:
        return None

    normalized = str(value).strip().lower()
    if normalized in ("", "auto", "unknown"):
        return None
    if normalized in ("single", "single-phase", "1", "1-phase"):
        return PHASE_TYPE_SINGLE
    if normalized in ("three", "three-phase", "3", "3-phase"):
        return PHASE_TYPE_THREE
    return None


def infer_phase_type(model: object, override: str | None = None) -> str:
    normalized_override = normalize_phase_type(override)
    if normalized_override is not None:
        return normalized_override

    if override not in (None, "", "Auto", "auto", "Unknown", "unknown"):
        LOG.warning(
            "Unsupported phase type override %r, falling back to auto", override
        )

    model_str = str(model or "").replace("\0", "").upper().strip()
    if not model_str:
        return PHASE_TYPE_UNKNOWN

    if any(marker in model_str for marker in _SINGLE_PHASE_MODEL_MARKERS):
        return PHASE_TYPE_SINGLE

    if any(marker in model_str for marker in _THREE_PHASE_MODEL_MARKERS):
        return PHASE_TYPE_THREE

    if "KTL" in model_str:
        return PHASE_TYPE_THREE

    return PHASE_TYPE_UNKNOWN


def safe_float(val: Any, default: float | None = 0.0) -> float | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        number = float(val)
    except (TypeError, ValueError, OverflowError):
        LOG.warning("Modbus value is invalid: %s, using %s", val, default)
        return default
    return number if math.isfinite(number) else default


def _clean_static_string(value: object, default: str) -> str:
    normalized = str(value or "").replace("\0", "").strip()
    return normalized or default


def _decode_range_register(
    payload: bytes, start_address: int, register: Register
) -> Any:
    offset = (register.value.address - start_address) * 2
    length = register.value.quantity * 2
    if offset < 0 or offset + length > len(payload):
        raise ValueError("register outside returned range")
    raw_value = datatypes.decode(
        payload[offset : offset + length],
        register.value.data_type,
    )
    if register.value.gain is None:
        return raw_value
    return raw_value / register.value.gain


def _victron_status_code(status: int | None) -> int:
    """Map Huawei 32089 to the Victron pvinverter /StatusCode enum."""
    if status == 0x0100:
        return 0  # Starting
    if status in (0x0200, 0x0201, 0x0202, 0x0203, 0x0A00):
        return 7  # Running, including power limiting and off-grid operation
    if status in (0x0300, 0x0302, 0x0303, 0x0307):
        return 10  # Fault, OVGR, communication shutdown or rapid cutoff
    if status in (0x0000, 0x0001, 0x0002, 0x0003, 0xA000):
        return 8  # Standby
    if status in (0x0301, 0x0304, 0x0305, 0x0306, 0x0308):
        return 8  # Stopped by command, power limitation, DC switches or low input
    return 99  # No equivalent Victron state, including test and inspection modes


class ModbusDataCollector2000Delux:
    def __init__(
        self,
        host: str = config.DEFAULT_MODBUS_HOST,
        port: int = config.DEFAULT_MODBUS_PORT,
        modbus_unit: int = config.DEFAULT_MODBUS_UNIT,
        power_correction_factor: float = config.DEFAULT_POWER_CORRECTION_FACTOR,
        inverter_factory: Callable[..., inverter.Sun2000] = inverter.Sun2000,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.power_sample_valid = False
        self.invSun2000 = inverter_factory(
            host=host, port=port, modbus_unit=modbus_unit
        )
        self.power_correction_factor = power_correction_factor
        self._phase_divisor = 3  # default to three-phase; may be updated later
        self._phase_type: str | None = None
        self._disabled_optional_keys: set[str] = set()
        self._main_range = _MAIN_DATA_RANGE
        self._rejected_combined_ends: set[int] = set()
        self._auxiliary_group_cache: dict[tuple[int, int], Batch] = {}
        self._auxiliary_group_updated_at: dict[tuple[int, int], float] = {}
        self._time_fn = time_fn
        self._diagnostics = self._alarms = False
        self.diagnostic_sample: Sample | None = None
        self._alerts: Alerts | None = None
        self._alarm_due = 0.0
        self._pv_refresh_failed = False

    def enable_diagnostics(self, *, alarms: bool) -> None:
        self._diagnostics = True
        self._alarms = alarms

    def _alarm_words(self, address: int, count: int) -> tuple[int, ...] | None:
        if str(address) in self._disabled_optional_keys:
            return None
        try:
            data = self.invSun2000.read_range(
                address, quantity=count, retries=1, retry_delay=0
            )
            return struct.unpack(f">{count}H", data)
        except inverter.InvalidResponseError:
            raise
        except inverter.UnsupportedRegisterError:
            self._disabled_optional_keys.add(str(address))
        except Exception as exc:
            LOG.debug("Alarm read unavailable at %s: %s", address, exc)
        return None

    def _read_alerts(self) -> Alerts | None:
        if not self._alarms:
            return None
        now = self._time_fn()
        if now >= self._alarm_due:
            self._alerts = None
            started = time.time()
            flags = self._alarm_words(32008, 3)
            fault = self._alarm_words(32090, 1)
            self._alerts = Alerts(
                (flags[0], flags[1], flags[2]) if flags else None,
                fault[0] if fault and fault[0] != 65535 else None,
                started,
            )
            self._alarm_due = now + 60
        return self._alerts

    def set_phase_type(self, phase_type: str | None) -> None:
        """Adjust per-phase calculations based on inverter topology."""
        self._phase_type = phase_type
        normalized_phase_type = normalize_phase_type(phase_type)
        if normalized_phase_type == PHASE_TYPE_THREE:
            self._phase_divisor = 3
        else:
            self._phase_divisor = 1

    @staticmethod
    def _group_cache_key(group: ReadGroup) -> tuple[int, int]:
        return (group["start"], group["end"])

    def _read_range_group(self, group: ReadGroup) -> Batch:
        optional_key = group.get("optional_key")
        cache_key = self._group_cache_key(group)
        cached_values = self._auxiliary_group_cache.get(cache_key)
        read_kwargs = self._build_group_read_kwargs(group, cached_values)

        if optional_key in self._disabled_optional_keys:
            return dict(cached_values or {})

        if cached_values is not None and self._can_reuse_cached_group(
            group, cached_values
        ):
            return dict(cached_values)

        try:
            payload = self.invSun2000.read_range(
                group["start"],
                end_address=group["end"],
                **read_kwargs,
            )
        except inverter.InvalidResponseError:
            # The connection is no longer in sync. A cached sample must not
            # conceal the failure from the service's offline handling.
            raise
        except inverter.UnsupportedRegisterError as err:
            if optional_key is not None:
                self._disable_optional_key(optional_key, group, err)
                return dict(cached_values or {})
            raise
        except Exception as err:
            LOG.debug(
                "Batch read %s-%s unavailable, falling back to single reads: %s",
                group["start"],
                group["end"],
                err,
            )
            if cached_values is not None:
                if group is _PV_INPUT_DATA_RANGE:
                    self._pv_refresh_failed = True
                LOG.debug(
                    "Using cached values for range %s-%s after read failure",
                    group["start"],
                    group["end"],
                )
                return dict(cached_values)
            return {}

        values = self._decode_group_payload(
            group,
            payload,
            payload_start=group["start"],
        )
        self._cache_group_values(group, values)
        return values

    def _can_reuse_cached_group(
        self, group: ReadGroup, cached_values: Batch | None
    ) -> bool:
        refresh_interval = group.get("refresh_interval_s")
        if refresh_interval is None or cached_values is None:
            return False

        updated_at = self._auxiliary_group_updated_at.get(self._group_cache_key(group))
        return (
            updated_at is not None and (self._time_fn() - updated_at) < refresh_interval
        )

    @staticmethod
    def _build_group_read_kwargs(
        group: ReadGroup, cached_values: Batch | None
    ) -> dict[str, int]:
        if group.get("refresh_interval_s") is not None and cached_values is not None:
            return {"retries": 1, "retry_delay": 0}
        return {}

    def _cache_group_values(self, group: ReadGroup, values: Batch) -> None:
        if group.get("refresh_interval_s") is None or not values:
            return

        cache_key = self._group_cache_key(group)
        self._auxiliary_group_cache[cache_key] = dict(values)
        self._auxiliary_group_updated_at[cache_key] = self._time_fn()

    def _decode_group_payload(
        self, group: ReadGroup, payload: bytes, *, payload_start: int
    ) -> Batch:
        values = {}
        for key, register in group["registers"].items():
            try:
                values[key] = _decode_range_register(payload, payload_start, register)
            except Exception as err:
                LOG.warning(
                    "Could not decode %s from batch %s-%s: %s",
                    key,
                    group["start"],
                    group["end"],
                    err,
                )
        return values

    def _read_live_batch_values(self) -> Batch:
        pv_cached_values = self._auxiliary_group_cache.get(
            self._group_cache_key(_PV_INPUT_DATA_RANGE)
        )
        if (
            self._main_range["end"] not in self._rejected_combined_ends
            and _PV_INPUT_DATA_RANGE["optional_key"] not in self._disabled_optional_keys
            and not self._can_reuse_cached_group(_PV_INPUT_DATA_RANGE, pv_cached_values)
        ):
            combined_kwargs = self._build_group_read_kwargs(
                _PV_INPUT_DATA_RANGE,
                pv_cached_values,
            )
            try:
                payload = self.invSun2000.read_range(
                    _LIVE_COMBINED_DATA_RANGE["start"],
                    end_address=self._main_range["end"],
                    **combined_kwargs,
                )
            except inverter.InvalidResponseError:
                raise
            except inverter.UnsupportedRegisterError:
                self._rejected_combined_ends.add(self._main_range["end"])
            except Exception as err:
                LOG.debug(
                    "Combined live read %s-%s unavailable, "
                    "falling back to separate reads: %s",
                    _LIVE_COMBINED_DATA_RANGE["start"],
                    self._main_range["end"],
                    err,
                )
            else:
                batch_values = self._decode_group_payload(
                    self._main_range,
                    payload,
                    payload_start=_LIVE_COMBINED_DATA_RANGE["start"],
                )
                pv_values = self._decode_group_payload(
                    _PV_INPUT_DATA_RANGE,
                    payload,
                    payload_start=_LIVE_COMBINED_DATA_RANGE["start"],
                )
                self._cache_group_values(_PV_INPUT_DATA_RANGE, pv_values)
                batch_values.update(pv_values)
                return batch_values

        try:
            batch_values = self._read_range_group(self._main_range)
        except inverter.UnsupportedRegisterError:
            if self._main_range is _LEGACY_MAIN_DATA_RANGE:
                raise
            # A gap before 32089 may reject the extended block even when the
            # device supports the status word. Keep the original power block.
            self._main_range = _LEGACY_MAIN_DATA_RANGE
            batch_values = self._read_range_group(self._main_range)
        batch_values.update(self._read_range_group(_PV_INPUT_DATA_RANGE))
        return batch_values

    def _read_device_status(self, batch_values: Batch) -> int | None:
        key = "_device_status"
        if key in self._disabled_optional_keys:
            return None
        value = batch_values.get(key)
        if value is None:
            try:
                value = self.invSun2000.read(_DEVICE_STATUS, retries=1)
            except inverter.InvalidResponseError:
                raise
            except inverter.UnsupportedRegisterError as err:
                address = _DEVICE_STATUS.value.address
                self._disable_optional_key(key, {"start": address, "end": address}, err)
                return None
            except Exception as err:
                LOG.debug("Device status unavailable: %s", err)
                return None
        # The common decoder divides by gain even for the U16 enum (gain 1).
        return int(value) if value is not None else None

    def _disable_optional_key(
        self, optional_key: str, group: Mapping[str, object], err: Exception
    ) -> None:
        if optional_key in self._disabled_optional_keys:
            return
        self._disabled_optional_keys.add(optional_key)
        LOG.info(
            "Disabling optional Modbus range %s-%s after hardware reject: %s",
            group["start"],
            group["end"],
            err,
        )

    def _read_register_value(
        self, key: str, register: Register, batch_values: Batch
    ) -> Any:
        if key in batch_values:
            return batch_values[key]
        return self.invSun2000.read(register)

    def _read_daily_energy_wh(
        self, batch_values: Batch
    ) -> tuple[float | None, Exception | None]:
        last_error: Exception | None = None
        realtime_key = "_daily_energy_realtime"
        legacy_key = "_daily_energy_legacy"

        if realtime_key not in self._disabled_optional_keys:
            try:
                daily_yield_raw = self._read_register_value(
                    realtime_key,
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime,
                    batch_values,
                )
                daily_yield_kwh = safe_float(daily_yield_raw, None)
                if daily_yield_kwh is not None:
                    return round(daily_yield_kwh * 1000.0, 1), None
            except inverter.UnsupportedRegisterError as err:
                self._disable_optional_key(
                    realtime_key,
                    _AUXILIARY_DATA_RANGES[-1],
                    err,
                )
                last_error = err
            except inverter.InvalidResponseError:
                raise
            except Exception as err:
                last_error = err

        try:
            daily_yield_raw = self._read_register_value(
                legacy_key,
                registers.InverterEquipmentRegister.DailyEnergyYield,
                batch_values,
            )
        except inverter.InvalidResponseError:
            raise
        except Exception as err:
            return None, err if last_error is None else last_error

        daily_yield_kwh = safe_float(daily_yield_raw, None)
        if daily_yield_kwh is None:
            return None, last_error
        return round(daily_yield_kwh * 1000.0, 1), last_error

    def _string_value(self, key: str, register: Register, batch: Batch) -> float | None:
        try:
            return safe_float(self._read_register_value(key, register, batch), None)
        except inverter.InvalidResponseError:
            raise
        except Exception:
            return None

    def _iter_pv_string_measurements(self, batch: Batch) -> Iterator[Measurement]:
        if _PV_INPUT_DATA_RANGE["optional_key"] in self._disabled_optional_keys:
            return
        for vk, ik, voltage, current in _PV_STRING_SPECS:
            yield self._string_value(vk, voltage, batch), self._string_value(
                ik, current, batch
            )

    def _collect_batch_values(self) -> Batch:
        batch_values = self._read_live_batch_values()
        for group in _AUXILIARY_DATA_RANGES:
            batch_values.update(self._read_range_group(group))
        return batch_values

    def _add_summaries(self, data: Batch, batch: Batch) -> list[Measurement]:
        lifetime = self._read_register_value(
            "_energy_forward", Register.AccumulatedEnergyYield, batch
        )
        today, error = self._read_daily_energy_wh(batch)
        if today is None and error is not None:
            LOG.warning("Could not read DailyEnergyYield: %s", error)
        data.update(
            energy_summary(safe_float(lifetime) or 0.0, today, self._phase_divisor)
        )

        frequency = self._read_register_value(
            "_grid_frequency", Register.GridFrequency, batch
        )
        factor = self._read_register_value("_power_factor", Register.PowerFactor, batch)
        data.update(
            ac_summary(
                data,
                self._phase_divisor,
                safe_float(frequency, None),
                safe_float(factor) or 0.0,
                self.power_correction_factor,
            )
        )
        strings = list(self._iter_pv_string_measurements(batch))
        data.update(pv_summary(strings, data["/Dc/Power"]))
        return strings

    def _diagnostic_readings(
        self,
        batch: Batch,
        status: int | None,
        strings: list[Measurement],
        compare_allowed: bool,
    ) -> Sample:
        # Reuse the exact block used for PV summaries. A cached block does
        # not provide a second observation, even after a failed refresh.
        key = self._group_cache_key(_PV_INPUT_DATA_RANGE)
        now = self._time_fn()
        stamp = self._auxiliary_group_updated_at.get(key, now)
        if self._pv_refresh_failed or not 0 <= now - stamp <= 12:
            strings = []

        def bounded(key: str, low: float, high: float) -> float | None:
            value = safe_float(batch.get(key), None)
            return value if value is not None and low <= value < high else None

        return Sample(
            stamp if strings else None,
            status,
            strings,
            bounded("_efficiency", 0, 100.01),
            bounded("_temperature", -100, 200),
            bounded("_resistance", 0, 65.535),
            self._read_alerts(),
            compare_allowed,
        )

    def getData(self) -> Batch | None:
        self.power_sample_valid = False
        self.diagnostic_sample = None
        self._pv_refresh_failed = False
        # The connect() method internally checks whether there's already a connection
        if not self.invSun2000.connect():
            LOG.error("Connection error Modbus TCP")
            return None

        data: Batch = {}
        batch_values = self._collect_batch_values()

        measured_power = True
        for path, spec in DIRECT_REGISTER_METRICS.items():
            raw = self._read_register_value(path, spec["register"], batch_values)
            value = safe_float(raw, None)
            if path in ("/Ac/Power", "/Ac/MaxPower") and value is None:
                # Preserve the existing UI fallback, but never model it as measured.
                measured_power = False
            data[path] = spec["initial"] if value is None else value

        strings = self._add_summaries(data, batch_values)
        status = self._read_device_status(batch_values)
        data["/Diagnostics/DeviceStatus"] = status
        data["/StatusCode"] = _victron_status_code(status)
        data["status_message"] = (
            "Device status unavailable"
            if status is None
            else _DEVICE_STATUS.value.mapping.get(
                status, f"Unknown status 0x{status:04X}"
            )
        )
        if self._diagnostics:
            self.diagnostic_sample = self._diagnostic_readings(
                batch_values,
                status,
                strings,
                measured_power and 0 < data["/Ac/Power"] < 0.98 * data["/Ac/MaxPower"],
            )
        # No partial sample can arm the read-only probe or Shadow Mode.
        self.power_sample_valid = measured_power
        return data

    def getStaticData(self, phase_type_override: str | None = None) -> Batch | None:
        """
        Collects static information from the inverter using Modbus TCP.
        Returns a dictionary with keys such as SN, ModelID, Model, FirmwareVersion,
        SoftwareVersion, HardwareVersion, etc.
        If a value cannot be read, uses a typed default and logs a warning.
        """
        if not self.invSun2000.connect():
            LOG.error("Connection error Modbus TCP")
            return None

        data: Batch = {}

        def safe_read(
            register: Register, name: str, default: str | int, formatted: bool = False
        ) -> Any:
            try:
                value = (
                    self.invSun2000.read_formatted(register)
                    if formatted
                    else self.invSun2000.read(register)
                )
            except inverter.InvalidResponseError:
                raise
            except Exception as e:
                LOG.warning("Could not read %s: %s", name, e)
                return default

            if isinstance(default, str):
                return _clean_static_string(value, default)
            return value

        try:
            for spec in _STATIC_DATA_SPECS:
                data[spec["name"]] = safe_read(
                    spec["register"],
                    spec["name"],
                    spec["default"],
                    formatted=spec.get("formatted", False),
                )
        except inverter.InvalidResponseError as exc:
            # The socket was dropped. Let startup retry the entire discovery.
            LOG.warning("Discarding partial inverter identity: %s", exc)
            return None

        data["PhaseType"] = infer_phase_type(
            data["Model"], override=phase_type_override
        )

        LOG.info(
            "Static inverter info collected for model %s (SN %s, phase %s)",
            data["Model"],
            data["SN"],
            data["PhaseType"],
        )
        LOG.debug("Static inverter metadata: %s", data)
        return data


if __name__ == "__main__":
    from dbus.mainloop.glib import DBusGMainLoop
    from .settings import HuaweiSUN2000Settings

    DBusGMainLoop(set_as_default=True)
    settings = HuaweiSUN2000Settings()
    device = inverter.Sun2000(
        host=settings.get("modbus_host"),
        port=settings.get("modbus_port"),
        modbus_unit=settings.get("modbus_unit"),
    )
    if device.connect():
        for field in sorted(Register, key=lambda item: item.name):
            print(f"{field.name}: {device.read_formatted(field)}")
