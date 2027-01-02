"""Collect read-only SUN2000 samples with block and register fallbacks."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Iterator, Mapping

from . import config
from . import device_identity
from .block_reader import AlarmReader, BlockReader
from .pv_diagnostics import Sample
from .metrics import DIRECT_REGISTER_METRICS
from .pv_metrics import Measurement, ac_summary, energy_summary, pv_summary
from .sun2000_modbus import inverter, registers
from .telemetry import Row
from .modbus_groups import (
    _PV_STRING_SPECS,
    _DEVICE_STATUS,
    _PV_INPUT_DATA_RANGE,
    _AUXILIARY_DATA_RANGES,
    _STATIC_DATA_SPECS,
    Batch,
    Register,
)

LOG = logging.getLogger(__name__)

PHASE_TYPE_SINGLE = "Single-phase"
PHASE_TYPE_THREE = "Three-phase"
PHASE_TYPE_UNKNOWN = "Unknown"

_SINGLE_PHASE_MODEL_MARKERS = ("-L1",)
_THREE_PHASE_MODEL_MARKERS = ("-M0", "-M1", "-M2", "-M3", "-M5", "-MB0", "-MAP0")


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


def safe_float(val: inverter.Value | None, default: float | None = 0.0) -> float | None:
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
        self._time_fn = time_fn
        self._blocks = BlockReader(self.invSun2000, time_fn, LOG)
        self._identity: device_identity.DeviceIdentity | None = None
        self._session: inverter.ConnectionKey | None = None
        self.session_restored = False
        self._diagnostics = False
        self.diagnostic_sample: Sample | None = None
        self._alarm_reader: AlarmReader | None = None

    @property
    def identity(self) -> device_identity.DeviceIdentity:
        """Read only at the boundary between discovery and service lifetimes."""
        if self._identity is None:
            raise RuntimeError("Huawei identity not established")
        return self._identity

    def enable_diagnostics(self, *, alarms: bool) -> None:
        self._diagnostics = True
        if alarms and self._alarm_reader is None:
            self._alarm_reader = AlarmReader(self.invSun2000, self._time_fn)
        elif not alarms:
            self._alarm_reader = None

    def set_phase_type(self, phase_type: str | None) -> None:
        """Adjust per-phase calculations based on inverter topology."""
        self._phase_type = phase_type
        normalized_phase_type = normalize_phase_type(phase_type)
        if normalized_phase_type == PHASE_TYPE_THREE:
            self._phase_divisor = 3
        else:
            self._phase_divisor = 1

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
                daily_yield_kwh = safe_float(daily_yield_raw, None)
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

        daily_yield_kwh = safe_float(daily_yield_raw, None)
        if daily_yield_kwh is None:
            return None, last_error
        return round(daily_yield_kwh * 1000.0, 1), last_error

    def _string_value(self, key: str, register: Register, batch: Batch) -> float | None:
        try:
            return safe_float(self._blocks.value(key, register, batch), None)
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
        self, direct: Mapping[str, float], batch: Batch
    ) -> tuple[Row, list[Measurement]]:
        data: Row = dict(direct)
        lifetime = self._blocks.value(
            "_energy_forward", Register.AccumulatedEnergyYield, batch
        )
        today, error = self._read_daily_energy_wh(batch)
        if today is None and error is not None:
            LOG.warning("Could not read DailyEnergyYield: %s", error)
        data.update(
            energy_summary(safe_float(lifetime) or 0.0, today, self._phase_divisor)
        )

        frequency = self._blocks.value("_grid_frequency", Register.GridFrequency, batch)
        factor = self._blocks.value("_power_factor", Register.PowerFactor, batch)
        data.update(
            ac_summary(
                direct,
                self._phase_divisor,
                safe_float(frequency, None),
                safe_float(factor) or 0.0,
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

    def discard_sample(self) -> None:
        """Only call once the worker has relinquished the connection."""
        self.power_sample_valid = False
        self.diagnostic_sample = None
        self._blocks.discard_sample()
        if self._alarm_reader is not None:
            self._alarm_reader.discard_sample()

    def _forget_session(self) -> None:
        self._session = None
        self.power_sample_valid = False
        self.diagnostic_sample = None
        self._blocks = BlockReader(self.invSun2000, self._time_fn, LOG)
        if self._alarm_reader is not None:
            self._alarm_reader = AlarmReader(self.invSun2000, self._time_fn)

    def _begin_sample(self) -> bool:
        self.session_restored = False
        if not self.invSun2000.connect():
            self._forget_session()
            return False
        key = self.invSun2000.connection_key
        if self._identity is not None and key != self._session:
            self._forget_session()
            if not self._identity.matches(self.invSun2000, key):
                return False
            self.session_restored = True
        self._session = key
        return True

    def read_diagnostic(
        self, start_address: int, *, quantity: int, retries: int, retry_delay: float
    ) -> bytes:
        """Do not attach a meter or probe reply from another socket to this PV."""
        if self._session != self.invSun2000.connection_key:
            raise ConnectionError("PV session ended")
        data = self.invSun2000.read_range(
            start_address, quantity=quantity, retries=retries, retry_delay=retry_delay
        )
        if self._session != self.invSun2000.connection_key:
            raise ConnectionError("Session changed during diagnostic read")
        return data

    def getData(self) -> Row | None:
        self.power_sample_valid = False
        self.diagnostic_sample = None
        try:
            if not self._begin_sample():
                LOG.warning("Cannot confirm the configured inverter")
                return None
            data = self._measure()
            if self.invSun2000.connection_key != self._session:
                raise ConnectionError("Session changed during PV read")
            if self._identity is not None:
                self._identity.check_rating(
                    data["/Ac/MaxPower"], self.power_sample_valid
                )
            return data
        except (ConnectionError, TimeoutError) as error:
            LOG.warning("Rejecting PV sample: %s", error)
            self._forget_session()
            return None

    def _measure(self) -> Row:
        direct: dict[str, float] = {}
        batch_values = self._blocks.collect()

        measured_power = True
        for path, spec in DIRECT_REGISTER_METRICS.items():
            raw = self._blocks.value(path, spec["register"], batch_values)
            value = safe_float(raw, None)
            if path in ("/Ac/Power", "/Ac/MaxPower") and value is None:
                # Preserve the existing UI fallback, but never model it as measured.
                measured_power = False
            direct[path] = spec["initial"] if value is None else value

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
        if self._diagnostics:
            self.diagnostic_sample = self._diagnostic_readings(
                batch_values,
                status,
                strings,
                measured_power
                and 0 < direct["/Ac/Power"] < 0.98 * direct["/Ac/MaxPower"],
            )
        # No partial sample can arm the read-only probe or Shadow Mode.
        self.power_sample_valid = measured_power
        return data

    def _static_value(
        self, register: Register, name: str, default: str | int, formatted: bool = False
    ) -> inverter.Value:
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

    def getStaticData(self, phase_type_override: str | None = None) -> Row | None:
        """
        Collects static information from the inverter using Modbus TCP.
        Returns a dictionary with keys such as SN, ModelID, Model, FirmwareVersion,
        SoftwareVersion, HardwareVersion, etc.
        If a value cannot be read, uses a typed default and logs a warning.
        """
        if not self.invSun2000.connect():
            LOG.error("Connection error Modbus TCP")
            return None

        key = self.invSun2000.connection_key
        data: Row = {}

        try:
            for spec in _STATIC_DATA_SPECS:
                data[spec["name"]] = self._static_value(
                    spec["register"],
                    spec["name"],
                    spec["default"],
                    formatted=spec.get("formatted", False),
                )
        except inverter.InvalidResponseError as exc:
            # The socket was dropped. Let startup retry the entire discovery.
            LOG.warning("Discarding partial inverter identity: %s", exc)
            return None

        if key != self.invSun2000.connection_key:
            self._forget_session()
            return None
        self._forget_session()
        self._identity = device_identity.DeviceIdentity(
            key[:3], data["SN"], data["Model"], data["FirmwareVersion"]
        )
        if device_identity.known(data["SN"], data["Model"]):
            self._session = key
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
            print(f"{field.name}: {device.read_formatted(field)!s}")
