"""Deterministic PyModbus client, exceptions, responses and registers."""

import types
from dbus_huaweisun2000_pvinverter.sun2000_modbus import inverter as inv, datatypes


class FakeModbusIOException(Exception):
    pass


class FakeConnectionException(FakeModbusIOException):
    pass


class Raised:
    def __init__(self, error):
        self.error = error


class FakeResponse:
    function_code = 3
    transaction_id = 1
    protocol_id = 0
    unit_id = 0

    def isError(self):
        return False

    def __init__(self, payload):
        self._payload = payload

    def encode(self):
        return bytes([len(self._payload)]) + self._payload


class FakeErrorResponse:
    transaction_id = 1
    protocol_id = 0
    unit_id = 0

    def __init__(self, *, function_code=131, exception_code=2):
        self.function_code = function_code
        self.exception_code = exception_code

    def isError(self):
        return True

    def __str__(self):
        return (
            f"Exception Response({self.function_code}, 3, "
            f"exception={self.exception_code})"
        )


class FakeModbus:
    def __init__(
        self,
        host,
        port,
        timeout,
        *,
        open_on_connect=True,
        open_sequence=None,
        read_results=None,
        close_error=None,
    ):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.open_on_connect = open_on_connect
        self.open_sequence = list(open_sequence or [])
        self.read_results = list(read_results or [])
        self.close_error = close_error
        self.connect_calls = 0
        self.close_calls = 0
        self.transaction = types.SimpleNamespace(tid=1)
        self.read_calls = []
        self._open = False

    def connect(self):
        self.connect_calls += 1
        if self.open_on_connect:
            self._open = True
        return self._open

    def close(self):
        self.close_calls += 1
        self._open = False
        if self.close_error is not None:
            raise self.close_error

    def is_socket_open(self):
        if self.open_sequence:
            self._open = self.open_sequence.pop(0)
        return self._open

    def read_holding_registers(self, address, quantity, unit):
        self.read_calls.append((address, quantity, unit))
        result = self.read_results.pop(0)
        if isinstance(result, Raised):
            raise result.error
        return result


def install_fake_client(monkeypatch, **client_kwargs):
    clients = []

    def factory(host, port, timeout):
        client = FakeModbus(host, port, timeout, **client_kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(inv, "ModbusTcpClient", factory)
    monkeypatch.setattr(inv, "ModbusIOException", FakeModbusIOException)
    monkeypatch.setattr(inv, "ConnectionException", FakeConnectionException)
    return clients


def make_register(
    *,
    address=123,
    quantity=1,
    data_type=datatypes.DataType.UINT16_BE,
    gain=None,
    unit=None,
    mapping=None,
):
    return types.SimpleNamespace(
        value=types.SimpleNamespace(
            address=address,
            quantity=quantity,
            data_type=data_type,
            gain=gain,
            unit=unit,
            mapping=mapping,
        )
    )


def make_monotonic(values):
    iterator = iter(values)

    def _monotonic():
        return next(iterator)

    return _monotonic
