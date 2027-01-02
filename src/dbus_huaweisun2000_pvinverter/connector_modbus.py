"""Collect read-only SUN2000 samples with block and register fallbacks."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from . import config, device_identity
from .block_reader import AlarmReader, BlockReader
from .modbus_session import (
    ModbusSession,
    PHASE_TYPE_SINGLE,
    PHASE_TYPE_THREE,
    PHASE_TYPE_UNKNOWN,
    infer_phase_type,
    normalize_phase_type,
)
from .pv_reader import PvReader, safe_float
from .pv_diagnostics import Sample
from .sun2000_modbus import inverter
from .telemetry import Row
from .modbus_groups import Register

__all__ = [
    "ModbusDataCollector2000Delux",
    "infer_phase_type",
    "normalize_phase_type",
    "safe_float",
    "PHASE_TYPE_SINGLE",
    "PHASE_TYPE_THREE",
    "PHASE_TYPE_UNKNOWN",
]

LOG = logging.getLogger(__name__)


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
        self._connection = ModbusSession(self.invSun2000, self._reset_readers)
        self.on_verified_rating: Callable[[], None] | None = None
        self._diagnostics = False
        self.diagnostic_sample: Sample | None = None
        self._alarm_reader: AlarmReader | None = None

    @property
    def identity(self) -> device_identity.DeviceIdentity:
        return self._connection.identity

    @property
    def session_restored(self) -> bool:
        return self._connection.restored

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

    def discard_sample(self) -> None:
        """Only call once the worker has relinquished the connection."""
        self.power_sample_valid = False
        self.diagnostic_sample = None
        self._blocks.discard_sample()
        if self._alarm_reader is not None:
            self._alarm_reader.discard_sample()

    def _reset_readers(self) -> None:
        self.power_sample_valid = False
        self.diagnostic_sample = None
        self._blocks = BlockReader(self.invSun2000, self._time_fn, LOG)
        if self._alarm_reader is not None:
            self._alarm_reader = AlarmReader(self.invSun2000, self._time_fn)

    def read_diagnostic(
        self, start_address: int, *, quantity: int, retries: int, retry_delay: float
    ) -> bytes:
        return self._connection.read_diagnostic(
            start_address, quantity=quantity, retries=retries, retry_delay=retry_delay
        )

    def getStaticData(self, phase_type_override: str | None = None) -> Row | None:
        return self._connection.discover(phase_type_override)

    def getData(self) -> Row | None:
        self.power_sample_valid = False
        self.diagnostic_sample = None
        try:
            if not self._connection.begin():
                LOG.warning("Cannot confirm the configured inverter")
                return None
            sample = PvReader(
                self._blocks,
                self._phase_divisor,
                self.power_correction_factor,
                self._alarm_reader,
            ).read(self._diagnostics)
            # An invalid instantaneous reading must not revoke a verified identity.
            self._connection.verify(sample.rating or 0.0, sample.rating is not None)
        except (ConnectionError, TimeoutError) as error:
            LOG.warning("Rejecting PV sample: %s", error)
            self._connection.forget()
            return None

        if self.on_verified_rating is not None:
            self.on_verified_rating()
            self.on_verified_rating = None
        self.diagnostic_sample = sample.diagnostic if sample.measured else None
        self.power_sample_valid = sample.measured
        return dict(sample.values)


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
