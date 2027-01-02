"""Build one typed measurement from read-only live and cached register blocks."""

from __future__ import annotations

import logging
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from .block_reader import AlarmReader, BlockReader
from .pv_diagnostics import Sample
from .metrics import DIRECT_REGISTER_METRICS
from .pv_metrics import Measurement, ac_summary, energy_summary, pv_summary
from .samples import measured_generation, scaled_measurement
from .sun2000_modbus import inverter, registers
from .sun2000_modbus.datatypes import DataType
from .modbus_groups import (
    _PV_STRING_SPECS,
    _DEVICE_STATUS,
    _PV_INPUT_DATA_RANGE,
    _AUXILIARY_DATA_RANGES,
    Batch,
    Register,
)

LOG = logging.getLogger(__package__ + ".connector_modbus")


def safe_float(val: inverter.Value | None, default: float | None = 0.0) -> float | None:
    if val is None or isinstance(val, bool):
        return default
    try:
        number = float(val)
    except (TypeError, ValueError, OverflowError):
        LOG.warning("Modbus value is invalid: %s, using %s", val, default)
        return default
    return number if math.isfinite(number) else default


def _measurement(register: Register, value: object) -> float | None:
    spec = register.value
    assert spec.gain is not None
    reading = scaled_measurement(
        value,
        spec.quantity * 16,
        spec.gain,
        signed=spec.data_type in (DataType.INT16_BE, DataType.INT32_BE),
    )
    if register is Register.PowerFactor and reading is not None and abs(reading) > 1:
        return None
    return reading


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


@dataclass(frozen=True, slots=True)
class MeasurementBatch:
    values: Mapping[str, object]
    rating: float | None
    measured: bool
    diagnostic: Sample | None


@dataclass(frozen=True, slots=True)
class PvReader:
    _blocks: BlockReader
    _phase_divisor: int
    power_correction_factor: float
    _alarm_reader: AlarmReader | None

    def _read_daily_energy_wh(
        self, batch_values: Batch
    ) -> tuple[float | None, Exception | None]:
        last_error: Exception | None = None
        realtime_key = "_daily_energy_realtime"

        if not self._blocks.disabled(realtime_key):
            try:
                daily_yield_raw = self._blocks.value(
                    realtime_key,
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime,
                    batch_values,
                )
                daily_yield_kwh = _measurement(
                    Register.DailyEnergyYieldRealtime, daily_yield_raw
                )
                if daily_yield_kwh is not None:
                    return round(daily_yield_kwh * 1000.0, 1), None
            except inverter.UnsupportedRegisterError as err:
                self._blocks.disable(
                    realtime_key,
                    _AUXILIARY_DATA_RANGES[-1],
                    err,
                )
                last_error = err
            except inverter.InvalidResponseError:
                raise
            except Exception as err:
                last_error = err

        return self._legacy_daily_energy(batch_values, last_error)

    def _legacy_daily_energy(
        self, batch_values: Batch, last_error: Exception | None
    ) -> tuple[float | None, Exception | None]:
        try:
            daily_yield_raw = self._blocks.value(
                "_daily_energy_legacy",
                registers.InverterEquipmentRegister.DailyEnergyYield,
                batch_values,
            )
        except inverter.InvalidResponseError:
            raise
        except Exception as err:
            return None, err if last_error is None else last_error

        daily_yield_kwh = _measurement(Register.DailyEnergyYield, daily_yield_raw)
        if daily_yield_kwh is None:
            return None, last_error
        return round(daily_yield_kwh * 1000.0, 1), last_error

    def _string_value(self, key: str, register: Register, batch: Batch) -> float | None:
        try:
            return _measurement(register, self._blocks.value(key, register, batch))
        except inverter.InvalidResponseError:
            raise
        except Exception:
            return None

    def _iter_pv_string_measurements(self, batch: Batch) -> Iterator[Measurement]:
        if self._blocks.disabled(_PV_INPUT_DATA_RANGE["optional_key"]):
            return
        for vk, ik, voltage, current in _PV_STRING_SPECS:
            yield self._string_value(vk, voltage, batch), self._string_value(
                ik, current, batch
            )

    def _summarize(
        self, direct: Mapping[str, float | None], batch: Batch
    ) -> tuple[dict[str, object], list[Measurement]]:
        data: dict[str, object] = dict(direct)
        lifetime = self._blocks.value(
            "_energy_forward", Register.AccumulatedEnergyYield, batch
        )
        today, error = self._read_daily_energy_wh(batch)
        if today is None and error is not None:
            LOG.warning("Could not read DailyEnergyYield: %s", error)
        data.update(
            energy_summary(
                _measurement(Register.AccumulatedEnergyYield, lifetime),
                today,
                self._phase_divisor,
            )
        )

        frequency = self._blocks.value("_grid_frequency", Register.GridFrequency, batch)
        factor = self._blocks.value("_power_factor", Register.PowerFactor, batch)
        data.update(
            ac_summary(
                direct,
                self._phase_divisor,
                _measurement(Register.GridFrequency, frequency),
                _measurement(Register.PowerFactor, factor),
                self.power_correction_factor,
            )
        )
        strings = (
            list(self._iter_pv_string_measurements(batch))
            if self._blocks.string_timestamp() is not None
            else []
        )
        data.update(pv_summary(strings, direct["/Dc/Power"]))
        return data, strings

    def _diagnostic_readings(
        self,
        batch: Batch,
        status: int | None,
        strings: list[Measurement],
        compare_allowed: bool,
    ) -> Sample:
        # Reuse the exact block used for PV summaries. A cached block does
        # not provide a second observation, even after a failed refresh.
        stamp = self._blocks.string_timestamp()
        if stamp is None:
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
            self._alarm_reader.poll() if self._alarm_reader else None,
            compare_allowed,
        )

    def read(self, diagnostics: bool) -> MeasurementBatch:
        direct: dict[str, float | None] = {}
        batch_values = self._blocks.collect()

        for path, spec in DIRECT_REGISTER_METRICS.items():
            raw = self._blocks.value(path, spec["register"], batch_values)
            direct[path] = _measurement(spec["register"], raw)

        power, rating = measured_generation(direct), direct["/Ac/MaxPower"]
        measured_power = power is not None and rating is not None

        data, strings = self._summarize(direct, batch_values)
        status = self._blocks.device_status(batch_values)
        data["/Diagnostics/DeviceStatus"] = status
        data["/StatusCode"] = _victron_status_code(status)
        data["status_message"] = (
            "Device status unavailable"
            if status is None
            else (_DEVICE_STATUS.value.mapping or {}).get(
                status, f"Unknown status 0x{status:04X}"
            )
        )
        diagnostic = None
        if diagnostics:
            diagnostic = self._diagnostic_readings(
                batch_values,
                status,
                strings,
                power is not None and rating is not None and 0 < power < 0.98 * rating,
            )
        return MeasurementBatch(
            MappingProxyType(data), direct["/Ac/MaxPower"], measured_power, diagnostic
        )
