"""Read Huawei's meter block through the inverter's existing FC03 session."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .samples import scaled_measurement
from .telemetry import Row, RangeReader
from .sun2000_modbus import datatypes
from .sun2000_modbus.registers import MeterEquipmentRegister as Meter

LOG = logging.getLogger(__name__)
START = Meter.MeterStatus.value.address
COUNT = Meter.MeterModelDetectionResult.value.address - START + 1
POLL_SECONDS = 5
RETRY_SECONDS = 60

IDENTITY = {
    "Status": Meter.MeterStatus,
    "Type": Meter.MeterType,
    "ModelDetection": Meter.MeterModelDetectionResult,
}
COMMON = {
    "Power": Meter.ActivePower,
    "ReactivePower": Meter.ReactivePower,
    "PowerFactor": Meter.PowerFactor,
    "Frequency": Meter.GridFrequency,
    "Energy/Export": Meter.PositiveActiveElectricity,
    "Energy/Import": Meter.ReverseActivePower,
    "Energy/Reactive": Meter.AccumulatedReactivePower,
    "L1/Voltage": Meter.APhaseVoltage,
    "L1/Current": Meter.APhaseCurrent,
    "L1/Power": Meter.APhaseActivePower,
}
THREE_PHASE = {
    "L2/Voltage": Meter.BPhaseVoltage,
    "L3/Voltage": Meter.CPhaseVoltage,
    "L2/Current": Meter.BPhaseCurrent,
    "L3/Current": Meter.CPhaseCurrent,
    "L2/Power": Meter.BPhaseActivePower,
    "L3/Power": Meter.CPhaseActivePower,
    "L1L2/Voltage": Meter.ABLineVoltage,
    "L2L3/Voltage": Meter.BCLineVoltage,
    "L3L1/Voltage": Meter.CALineVoltage,
}
FIELDS = {**IDENTITY, **COMMON, **THREE_PHASE}


def _decode_field(payload: bytes, field: Meter) -> float | None:
    reg = field.value
    offset = (reg.address - START) * 2
    raw = datatypes.decode(payload[offset : offset + reg.quantity * 2], reg.data_type)
    if not isinstance(raw, int):
        raise ValueError("Expected a numeric meter register")
    if reg.mapping is not None:
        return raw if raw in reg.mapping else None

    assert reg.gain is not None
    # All measurements are signed. In particular, 0xffffffff is a valid -1 W.
    if field is Meter.PowerFactor and abs(raw) > reg.gain:
        return None
    value = raw if reg.gain == 1 else raw / reg.gain
    return scaled_measurement(value, reg.quantity * 16, reg.gain, signed=True)


def decode_meter(payload: bytes) -> Row:
    if len(payload) != COUNT * 2:
        raise ValueError(f"Expected {COUNT * 2} meter bytes, got {len(payload)}")
    data: Row = dict.fromkeys(FIELDS)
    for name, field in IDENTITY.items():
        data[name] = _decode_field(payload, field)
    if data["Status"] == 0:
        data["State"] = "offline"
    elif data["Status"] != 1 or data["Type"] is None:
        data["State"] = "unavailable"
    elif data["ModelDetection"] != 1:
        data["State"] = {0: "identifying", 2: "mismatch"}.get(
            data["ModelDetection"], "unavailable"
        )
    else:
        data["State"] = "online"
        for name, field in FIELDS.items():
            if name in IDENTITY or (data["Type"] == 0 and name in THREE_PHASE):
                continue
            data[name] = _decode_field(payload, field)
            if data[name] is None:
                data["State"] = "partial"
    return data


def empty_snapshot(state: str) -> Row:
    return {**dict.fromkeys(FIELDS), "State": state, "LastUpdateTimestamp": None}


class SmartMeterMonitor:
    def __init__(
        self, read_range: RangeReader, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._read_range = read_range
        self._clock = clock
        self._next_poll = 0.0

    def reset(self) -> None:
        self._next_poll = 0.0

    def poll(self, *, inverter_connected: bool = True) -> Row | None:
        """Return a complete snapshot, or None between scheduled meter reads."""
        if not inverter_connected:
            self.reset()
            return empty_snapshot("inverter-offline")
        if self._clock() < self._next_poll:
            return None
        try:
            payload = self._read_range(START, quantity=COUNT, retries=1, retry_delay=0)
            data = decode_meter(payload)
        except Exception as error:
            # A meter failure is independent of the completed PV poll. Never
            # retry 22 individual fields on a busy or unsupported dongle.
            self._next_poll = self._clock() + RETRY_SECONDS
            LOG.warning(
                "Smart Meter read failed, retry in %ds: %s", RETRY_SECONDS, error
            )
            return empty_snapshot("read-error")

        online = data["State"] in ("online", "partial")
        data["LastUpdateTimestamp"] = time.time() if online else None
        self._next_poll = self._clock() + (POLL_SECONDS if online else RETRY_SECONDS)
        return data
