"""Bind a running PV service to the identity from its original discovery."""

from dataclasses import dataclass

from .sun2000_modbus.inverter import ConnectionKey, Sun2000
from .sun2000_modbus.registers import InverterEquipmentRegister as Register


def known(serial: object, model: object) -> bool:
    return all(
        isinstance(text, str)
        and text.strip().lower() not in ("", "0", "x", "unknown", "none")
        for text in (serial, model)
    )


@dataclass
class DeviceIdentity:
    endpoint: tuple[str, int, int]
    serial: str
    model: str
    firmware: str
    rating: float | None = None

    def matches(self, device: Sun2000, key: ConnectionKey) -> bool:
        if not known(self.serial, self.model) or self.endpoint != key[:3]:
            return False
        try:
            serial = device.read(Register.SN)
            model = device.read_formatted(Register.Model)
            firmware = device.read_formatted(Register.FirmwareVersion)
        except Exception:
            return False
        fields = tuple(
            str(value).replace("\0", "").strip() for value in (serial, model, firmware)
        )
        return key == device.connection_key and fields == (
            self.serial,
            self.model,
            self.firmware,
        )

    def check_rating(self, watts: float, measured: bool) -> None:
        if not measured or not 0 < watts < 2**31 - 1 or int(watts) != watts:
            raise ConnectionError("Unverified inverter rating")
        if self.rating is not None and watts != self.rating:
            raise ConnectionError("Inverter rating changed")
        self.rating = watts
