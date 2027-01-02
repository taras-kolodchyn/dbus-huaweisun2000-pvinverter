from __future__ import annotations

import logging
import struct
import time
from typing import Protocol, TYPE_CHECKING

from .registers import InverterEquipmentRegister

try:
    from pymodbus.client import ModbusTcpClient
except ImportError:  # pragma: no cover - legacy pymodbus 2.x
    from pymodbus.client.sync import ModbusTcpClient

from pymodbus.exceptions import ModbusIOException

try:
    from pymodbus.exceptions import ConnectionException
except ImportError:  # pragma: no cover - legacy pymodbus 2.x names

    if not TYPE_CHECKING:

        class ConnectionException(ModbusIOException):
            pass


from .. import config
from . import datatypes

Value = datatypes.Value
Retry = tuple[int, float]
ConnectionKey = tuple[str, int, int, object]


class Response(Protocol):
    def encode(self) -> bytes: ...
    def isError(self) -> bool: ...


LOG = logging.getLogger(__name__)


class ModbusResponseError(ModbusIOException):
    def __init__(self, address: int, quantity: int, response: object) -> None:
        end_address = address + quantity - 1
        self.address = address
        self.quantity = quantity
        self.end_address = end_address
        self.response = response
        self.function_code = getattr(response, "function_code", None)
        self.exception_code = getattr(
            response,
            "exception_code",
            getattr(response, "exceptionCode", None),
        )
        super().__init__(
            "Modbus exception response while reading "
            f"{address}-{end_address}: {response}"
        )


class UnsupportedRegisterError(ModbusResponseError):
    pass


class InvalidResponseError(ModbusIOException):
    """The reply cannot be attributed to the requested holding registers."""


def _checked_payload(
    response: Response, address: int, quantity: int, *, tid: int | None, unit: int
) -> bytes:
    if isinstance(response, ModbusIOException):
        raise response

    # Check identity before classifying exceptions. A stale illegal-address
    # response must never cause the driver to disable an optional range.
    if tid is None or getattr(response, "transaction_id", None) != tid:
        raise InvalidResponseError(f"Unexpected transaction ID for {address}")
    if getattr(response, "protocol_id", None) != 0:
        raise InvalidResponseError(f"Expected Modbus TCP protocol ID 0 for {address}")
    if getattr(response, "unit_id", None) != unit:
        raise InvalidResponseError(f"Unexpected unit ID for {address}")
    function = getattr(response, "function_code", None)
    if function == 0x83 and response.isError():
        code = getattr(
            response, "exception_code", getattr(response, "exceptionCode", None)
        )
        if code == 2:
            raise UnsupportedRegisterError(address, quantity, response)
        raise ModbusResponseError(address, quantity, response)
    if function != 3 or response.isError():
        raise InvalidResponseError(f"Expected FC03 for {address}")

    payload = response.encode()
    expected = quantity * 2
    if len(payload) != expected + 1 or payload[0] != expected:
        raise InvalidResponseError(
            f"Expected {expected} data bytes for {address}, got {len(payload) - 1}"
        )
    return payload[1:]


class Sun2000:
    def __init__(
        self,
        host: str,
        port: int = config.DEFAULT_MODBUS_PORT,
        timeout: float = 5,
        wait: float = 2,
        modbus_unit: int = config.DEFAULT_MODBUS_UNIT,
        retries: int = 3,
        retry_delay: float = 1,
    ) -> None:
        # 'retries' - number of attempts to read a register in case of errors
        # 'retry_delay' - delay in seconds between retry attempts
        self._connect_timeout = max(wait, 0)
        self._connect_poll_interval = 0.1
        self._post_connect_delay = max(wait, 0)
        self.modbus_unit = modbus_unit
        self.inverter = ModbusTcpClient(
            host,
            port,
            timeout=timeout,
        )
        self.retries = retries
        self.retry_delay = retry_delay
        self._host = host
        self._port = port

    @property
    def connection_key(self) -> ConnectionKey:
        """Keep the actual socket object, even if a library retry reuses its fd."""
        client = self.inverter
        return client.host, client.port, self.modbus_unit, client.socket

    @staticmethod
    def _is_fast_retry_error(error: object) -> bool:
        message = str(error)
        return (
            "Connection unexpectedly closed" in message
            or "No Response received from the remote unit" in message
            or "Unable to decode response" in message
        )

    def connect(self, post_connect_delay: float | None = None) -> bool:
        if self.isConnected():
            return True

        effective_post_connect_delay = (
            self._post_connect_delay
            if post_connect_delay is None
            else max(float(post_connect_delay), 0.0)
        )
        self.inverter.connect()
        deadline = time.monotonic() + max(self._connect_timeout, 0)
        while not self.isConnected() and time.monotonic() < deadline:
            time.sleep(self._connect_poll_interval)

        if self.isConnected():
            if effective_post_connect_delay:
                time.sleep(effective_post_connect_delay)
            LOG.info("Successfully connected to inverter %s:%s", self._host, self._port)
            return True

        LOG.error(
            "Connection to inverter %s:%s failed after %.1fs",
            self._host,
            self._port,
            self._connect_timeout,
        )
        return False

    def disconnect(self) -> None:
        """Close the underlying tcp socket"""
        # Some Sun2000 models with the SDongle WLAN-FE
        # require the TCP connection to be closed
        # as soon as possible.
        # Leaving the TCP connection open for an extended time may cause
        # dongle reboots and/or FusionSolar portal
        # updates to be delayed or even paused.
        self.inverter.close()

    def isConnected(self) -> bool:
        """Check if underlying tcp socket is open"""
        return self.inverter.is_socket_open()

    def _resolve_retry_policy(
        self, retries: int | None = None, retry_delay: float | None = None
    ) -> Retry:
        effective_retries = self.retries if retries is None else retries
        effective_retry_delay = self.retry_delay if retry_delay is None else retry_delay
        return max(int(effective_retries), 1), max(float(effective_retry_delay), 0.0)

    def _reconnect_for_retry(self, *, fast: bool = False) -> None:
        try:
            self.disconnect()
        except Exception as disconnect_ex:
            LOG.warning("Error while disconnecting: %s", disconnect_ex)
        try:
            self.connect(post_connect_delay=0 if fast else None)
        except Exception as connect_ex:
            LOG.warning("Error while reconnecting: %s", connect_ex)

    def read_raw_value(
        self,
        register: InverterEquipmentRegister,
        retries: int | None = None,
        retry_delay: float | None = None,
    ) -> datatypes.RawValue:
        data = self.read_range(
            register.value.address,
            quantity=register.value.quantity,
            retries=retries,
            retry_delay=retry_delay,
        )
        return datatypes.decode(data, register.value.data_type)

    def _read_block(self, address: int, quantity: int) -> bytes:
        try:
            response = self.inverter.read_holding_registers(
                address, quantity, unit=self.modbus_unit
            )
            return _checked_payload(
                response,
                address,
                quantity,
                tid=self.inverter.transaction.tid,
                unit=self.modbus_unit,
            )
        except (IndexError, struct.error) as exc:
            # A truncated PDU can fail inside PyModbus before we get a response.
            raise InvalidResponseError(f"Malformed response for {address}") from exc

    def read(
        self,
        register: InverterEquipmentRegister,
        retries: int | None = None,
        retry_delay: float | None = None,
    ) -> Value:
        raw_value = self.read_raw_value(
            register,
            retries=retries,
            retry_delay=retry_delay,
        )

        return datatypes.apply_gain(raw_value, register.value.gain)

    def read_formatted(
        self,
        register: InverterEquipmentRegister,
        retries: int | None = None,
        retry_delay: float | None = None,
    ) -> Value:
        value = self.read(
            register,
            retries=retries,
            retry_delay=retry_delay,
        )

        if register.value.unit is not None:
            return f"{value!s} {register.value.unit}"
        elif register.value.mapping is not None:
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            return (
                register.value.mapping.get(value, "undefined")
                if isinstance(value, int)
                else "undefined"
            )
        else:
            return value

    def read_range(
        self,
        start_address: int,
        quantity: int = 0,
        end_address: int = 0,
        retries: int | None = None,
        retry_delay: float | None = None,
    ) -> bytes:
        quantity = self._range_size(start_address, quantity, end_address)
        return self._read_with_retries(start_address, quantity, retries, retry_delay)

    def _range_size(self, start_address: int, quantity: int, end_address: int) -> int:
        if quantity == 0 and end_address == 0:
            raise ValueError(
                "Either parameter quantity or end_address is required and must be "
                "greater than 0"
            )
        if quantity != 0 and end_address != 0:
            raise ValueError(
                "Only one parameter quantity or end_address should be defined"
            )
        if end_address != 0 and end_address <= start_address:
            raise ValueError("end_address must be greater than start_address")

        if not self.isConnected():
            raise ValueError("Inverter is not connected")

        if end_address != 0:
            quantity = end_address - start_address + 1

        return quantity

    def _read_with_retries(
        self,
        start_address: int,
        quantity: int,
        retries: int | None,
        retry_delay: float | None,
    ) -> bytes:
        effective_retries, effective_retry_delay = self._resolve_retry_policy(
            retries=retries,
            retry_delay=retry_delay,
        )
        attempt = 0
        while True:
            try:
                return self._read_block(start_address, quantity)
            except UnsupportedRegisterError:
                raise
            except (ConnectionException, ModbusIOException, InvalidResponseError) as ex:
                LOG.error("Range read attempt %d failed: %s", attempt + 1, ex)
                attempt += 1
                if attempt >= effective_retries:
                    if isinstance(ex, InvalidResponseError):
                        # Drop any queued frames even on a single-attempt read.
                        self.disconnect()
                    raise
                fast_retry = attempt == 1 and self._is_fast_retry_error(ex)
                if fast_retry:
                    LOG.debug(
                        "Fast retrying range %s-%s after transport error",
                        start_address,
                        start_address + quantity - 1,
                    )
                elif effective_retry_delay:
                    time.sleep(effective_retry_delay)
                self._reconnect_for_retry(fast=fast_retry)
