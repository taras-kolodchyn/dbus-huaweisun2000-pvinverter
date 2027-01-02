"""Verify discovery and bind related reads to a single SUN2000 socket."""

from __future__ import annotations

from collections.abc import Callable
import logging

from . import device_identity
from .modbus_groups import Register, _STATIC_DATA_SPECS
from .sun2000_modbus import inverter
from .telemetry import Row

LOG = logging.getLogger(__package__ + ".connector_modbus")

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


def _clean_static_string(value: object, default: str) -> str:
    normalized = str(value or "").replace("\0", "").strip()
    return normalized or default


class ModbusSession:
    def __init__(self, device: inverter.Sun2000, reset: Callable[[], None]) -> None:
        self.device = device
        self._reset = reset
        self._identity: device_identity.DeviceIdentity | None = None
        self._session: inverter.ConnectionKey | None = None
        self.restored = False

    @property
    def identity(self) -> device_identity.DeviceIdentity:
        """Read only at the boundary between discovery and service lifetimes."""
        if self._identity is None:
            raise RuntimeError("Huawei identity not established")
        return self._identity

    def forget(self) -> None:
        self._session = None
        self._reset()

    def verify(self, rating: float, measured: bool) -> None:
        if self.device.connection_key != self._session:
            raise ConnectionError("Session changed during PV read")
        if self._identity is not None:
            self._identity.check_rating(rating, measured)

    def begin(self) -> bool:
        self.restored = False
        if not self.device.connect():
            self.forget()
            return False
        key = self.device.connection_key
        if self._identity is not None and key != self._session:
            self.forget()
            if not self._identity.matches(self.device, key):
                return False
            self.restored = True
        self._session = key
        return True

    def read_diagnostic(
        self, start_address: int, *, quantity: int, retries: int, retry_delay: float
    ) -> bytes:
        """Do not attach a meter or probe reply from another socket to this PV."""
        if self._session != self.device.connection_key:
            raise ConnectionError("PV session ended")
        data = self.device.read_range(
            start_address, quantity=quantity, retries=retries, retry_delay=retry_delay
        )
        if self._session != self.device.connection_key:
            raise ConnectionError("Session changed during diagnostic read")
        return data

    def _static_value(
        self, register: Register, name: str, default: str | int, formatted: bool = False
    ) -> inverter.Value:
        try:
            value = (
                self.device.read_formatted(register)
                if formatted
                else self.device.read(register)
            )
        except inverter.InvalidResponseError:
            raise
        except Exception as e:
            LOG.warning("Could not read %s: %s", name, e)
            return default

        if isinstance(default, str):
            return _clean_static_string(value, default)
        return value

    def discover(self, phase_type_override: str | None = None) -> Row | None:
        """
        Collects static information from the inverter using Modbus TCP.
        Returns a dictionary with keys such as SN, ModelID, Model, FirmwareVersion,
        SoftwareVersion, HardwareVersion, etc.
        If a value cannot be read, uses a typed default and logs a warning.
        """
        if not self.device.connect():
            LOG.error("Connection error Modbus TCP")
            return None

        key = self.device.connection_key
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

        if key != self.device.connection_key:
            self.forget()
            return None
        self.forget()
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
