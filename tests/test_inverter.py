"""Modbus framing, validation and reconnects."""

import pytest
from driver_lab.modbus import (
    FakeConnectionException,
    FakeErrorResponse,
    FakeModbusIOException,
    FakeResponse,
    Raised,
    datatypes,
    install_fake_client,
    inv,
    make_monotonic,
    make_register,
)


def test_connect_waits_until_socket_opens(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        open_on_connect=False,
        open_sequence=[False, False, True],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    monkeypatch.setattr(inv.time, "monotonic", make_monotonic([0.0, 0.1]))

    inverter = inv.Sun2000("inverter.local", wait=1, timeout=1)

    assert inverter.connect() is True
    assert clients[0].connect_calls == 1


def test_connect_returns_false_when_socket_never_opens(monkeypatch):
    install_fake_client(
        monkeypatch,
        open_on_connect=False,
        open_sequence=[False, False, False],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    monkeypatch.setattr(inv.time, "monotonic", make_monotonic([0.0, 0.1, 0.3]))

    inverter = inv.Sun2000("inverter.local", wait=0.2, timeout=1)

    assert inverter.connect() is False


def test_read_raw_value_requires_open_connection(monkeypatch):
    install_fake_client(monkeypatch)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0)

    with pytest.raises(ValueError, match="not connected"):
        inverter.read_raw_value(make_register())


def test_read_and_read_formatted_decode_gain_units_and_mapping(monkeypatch):
    payload = datatypes.encode(1234, datatypes.DataType.UINT16_BE)
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            FakeResponse(payload),
            FakeResponse(payload),
            FakeResponse(payload),
            FakeResponse(datatypes.encode(7, datatypes.DataType.UINT16_BE)),
        ],
    )
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0)
    clients[0]._open = True

    assert inverter.read(make_register(gain=10)) == 123.4
    assert inverter.read_formatted(make_register(gain=10, unit="W")) == "123.4 W"
    assert (
        inverter.read_formatted(make_register(mapping={1234: "grid-connected"}))
        == "grid-connected"
    )
    assert inverter.read_formatted(make_register(mapping={1: "standby"})) == "undefined"


def test_read_raw_value_retries_when_modbus_returns_exception_object(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            FakeModbusIOException("unit did not respond"),
            FakeResponse(datatypes.encode(4660, datatypes.DataType.UINT16_BE)),
        ],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=2)
    clients[0]._open = True

    value = inverter.read_raw_value(make_register(address=32080))

    assert value == 4660
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1
    assert clients[0].read_calls == [
        (32080, 1, inverter.modbus_unit),
        (32080, 1, inverter.modbus_unit),
    ]


def test_read_raw_value_raises_last_exception_after_retries(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            FakeModbusIOException("timeout-1"),
            FakeModbusIOException("timeout-2"),
        ],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=2)
    clients[0]._open = True

    with pytest.raises(FakeModbusIOException, match="timeout-2"):
        inverter.read_raw_value(make_register())


def test_read_raw_value_single_retry_override_skips_reconnect(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[Raised(FakeConnectionException("link down"))],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=1, retries=3)
    clients[0]._open = True

    with pytest.raises(FakeConnectionException, match="link down"):
        inverter.read_raw_value(make_register(), retries=1, retry_delay=0)

    assert clients[0].close_calls == 0
    assert clients[0].connect_calls == 0
    assert clients[0].read_calls == [(123, 1, inverter.modbus_unit)]


def test_read_raw_value_fast_retry_skips_retry_and_post_connect_delay(monkeypatch):
    payload = datatypes.encode(42, datatypes.DataType.UINT16_BE)
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            Raised(FakeConnectionException("Connection unexpectedly closed")),
            FakeResponse(payload),
        ],
    )
    sleep_calls = []
    monkeypatch.setattr(inv.time, "sleep", sleep_calls.append)
    inverter = inv.Sun2000("inverter.local", wait=2, retry_delay=1, retries=2)
    clients[0]._open = True

    value = inverter.read_raw_value(make_register(address=32080))

    assert value == 42
    assert sleep_calls == []
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1


def test_read_raw_value_generic_retry_keeps_backoff_and_post_connect_delay(monkeypatch):
    payload = datatypes.encode(42, datatypes.DataType.UINT16_BE)
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            Raised(FakeConnectionException("timeout")),
            FakeResponse(payload),
        ],
    )
    sleep_calls = []
    monkeypatch.setattr(inv.time, "sleep", sleep_calls.append)
    inverter = inv.Sun2000("inverter.local", wait=2, retry_delay=1, retries=2)
    clients[0]._open = True

    value = inverter.read_raw_value(make_register(address=32080))

    assert value == 42
    assert sleep_calls == [1.0, 2.0]
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1


def test_read_raw_value_raises_unsupported_register_without_retry(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[FakeErrorResponse(exception_code=2)],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=3)
    clients[0]._open = True

    with pytest.raises(inv.UnsupportedRegisterError, match="123-123"):
        inverter.read_raw_value(make_register())

    assert clients[0].close_calls == 0
    assert clients[0].connect_calls == 0
    assert clients[0].read_calls == [(123, 1, inverter.modbus_unit)]


def test_read_range_validates_parameters(monkeypatch):
    install_fake_client(monkeypatch)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0)

    with pytest.raises(ValueError, match="Either parameter quantity or end_address"):
        inverter.read_range(100)

    with pytest.raises(ValueError, match="Only one parameter quantity or end_address"):
        inverter.read_range(100, quantity=2, end_address=110)

    with pytest.raises(
        ValueError, match="end_address must be greater than start_address"
    ):
        inverter.read_range(100, end_address=100)

    with pytest.raises(ValueError, match="not connected"):
        inverter.read_range(100, quantity=2)


def test_read_range_retries_after_connection_exception(monkeypatch):
    payload = b"\x00\x01\x00\x02\x00\x03"
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            Raised(FakeConnectionException("link down")),
            FakeResponse(payload),
        ],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=2)
    clients[0]._open = True

    result = inverter.read_range(40000, end_address=40002)

    assert result == payload
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1
    assert clients[0].read_calls == [
        (40000, 3, inverter.modbus_unit),
        (40000, 3, inverter.modbus_unit),
    ]


def test_read_range_single_retry_override_skips_reconnect(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[Raised(FakeConnectionException("link down"))],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=1, retries=3)
    clients[0]._open = True

    with pytest.raises(FakeConnectionException, match="link down"):
        inverter.read_range(40000, quantity=3, retries=1, retry_delay=0)

    assert clients[0].close_calls == 0
    assert clients[0].connect_calls == 0
    assert clients[0].read_calls == [(40000, 3, inverter.modbus_unit)]


def test_read_range_fast_retry_skips_retry_and_post_connect_delay(monkeypatch):
    payload = b"\x00\x01\x00\x02\x00\x03"
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            Raised(
                FakeConnectionException("No Response received from the remote unit")
            ),
            FakeResponse(payload),
        ],
    )
    sleep_calls = []
    monkeypatch.setattr(inv.time, "sleep", sleep_calls.append)
    inverter = inv.Sun2000("inverter.local", wait=2, retry_delay=1, retries=2)
    clients[0]._open = True

    result = inverter.read_range(40000, end_address=40002)

    assert result == payload
    assert sleep_calls == []
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1


def test_read_range_generic_retry_keeps_backoff_and_post_connect_delay(monkeypatch):
    payload = b"\x00\x01\x00\x02\x00\x03"
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            Raised(FakeConnectionException("timeout")),
            FakeResponse(payload),
        ],
    )
    sleep_calls = []
    monkeypatch.setattr(inv.time, "sleep", sleep_calls.append)
    inverter = inv.Sun2000("inverter.local", wait=2, retry_delay=1, retries=2)
    clients[0]._open = True

    result = inverter.read_range(40000, end_address=40002)

    assert result == payload
    assert sleep_calls == [1.0, 2.0]
    assert clients[0].close_calls == 1
    assert clients[0].connect_calls == 1


def test_read_range_raises_unsupported_register_without_retry(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[FakeErrorResponse(exception_code=2)],
    )
    monkeypatch.setattr(inv.time, "sleep", lambda *_: None)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=3)
    clients[0]._open = True

    with pytest.raises(inv.UnsupportedRegisterError, match="40562-40563"):
        inverter.read_range(40562, quantity=2)

    assert clients[0].close_calls == 0
    assert clients[0].connect_calls == 0
    assert clients[0].read_calls == [(40562, 2, inverter.modbus_unit)]


@pytest.mark.parametrize("single", [True, False])
@pytest.mark.parametrize(
    "fault",
    [
        "short",
        "long",
        "count",
        "wrong_tid",
        "missing_tid",
        "protocol",
        "protocol_error",
        "unit",
        "function",
        "stale_error",
        "wrong_error_function",
        "empty",
    ],
)
def test_bad_reply_invalidates_session_before_decode(monkeypatch, single, fault):
    reply = FakeResponse(bytes(4))
    if fault == "short":
        reply = FakeResponse(bytes(2))
    elif fault == "long":
        reply = FakeResponse(bytes(6))
    elif fault == "count":
        reply.encode = lambda: bytes([2]) + bytes(4)
    elif fault == "wrong_tid":
        reply.transaction_id = 0
    elif fault == "missing_tid":
        reply.transaction_id = None
    elif fault in ("protocol", "protocol_error"):
        if fault == "protocol_error":
            reply = FakeErrorResponse()
        reply.protocol_id = 1
    elif fault == "unit":
        reply.unit_id = 3
    elif fault == "function":
        reply.function_code = 4
    elif fault == "stale_error":
        reply = FakeErrorResponse()
        reply.transaction_id = 0
    elif fault == "wrong_error_function":
        reply = FakeErrorResponse(function_code=132)
    elif fault == "empty":
        reply = None
    clients = install_fake_client(monkeypatch, read_results=[reply])
    inverter = inv.Sun2000("inverter.local", wait=0, retries=1)
    client = clients[0]
    client._open = True
    with pytest.raises(inv.InvalidResponseError):
        if single:
            inverter.read_raw_value(
                make_register(quantity=2, data_type=datatypes.DataType.UINT32_BE)
            )
        else:
            inverter.read_range(32080, quantity=2)
    assert not client.is_socket_open()
    assert client.close_calls == 1


def test_mismatched_tid_retries_on_new_socket(monkeypatch):
    old = FakeResponse(b"\x00\x2a")
    old.transaction_id = 0xFFFF
    current = FakeResponse(b"\x00\x00")
    current.transaction_id = 0
    clients = install_fake_client(monkeypatch, read_results=[old, current])
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0, retries=2)
    client = clients[0]
    client.transaction.tid = 0
    client._open = True
    assert inverter.read_raw_value(make_register()) == 0
    assert client.connect_calls == client.close_calls == 1


def test_busy_reply_never_disables_an_optional_register(monkeypatch):
    clients = install_fake_client(
        monkeypatch, read_results=[FakeErrorResponse(exception_code=6)]
    )
    device = inv.Sun2000("test.invalid", wait=0, retries=1)
    assert device.connect()
    assert device.connect()
    assert clients[0].connect_calls == 1
    with pytest.raises(inv.ModbusResponseError) as error:
        device.read_range(40125, quantity=1)
    assert error.value.exception_code == 6
    assert not isinstance(error.value, inv.UnsupportedRegisterError)


def test_malformed_pdu_invalidates_socket_before_following_poll(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        read_results=[Raised(IndexError("truncated")), FakeResponse(b"\x00\x2a")],
    )
    device = inv.Sun2000("test.invalid", wait=0, retries=1)
    assert device.connect()
    with pytest.raises(inv.InvalidResponseError):
        device.read(make_register())
    assert not clients[0].is_socket_open()
    assert device.connect()
    assert device.read_formatted(make_register()) == 42


def test_transport_teardown_errors_do_not_hide_last_failed_read(monkeypatch):
    clients = install_fake_client(
        monkeypatch,
        close_error=OSError("socket closed"),
        read_results=[FakeModbusIOException("first"), FakeModbusIOException("last")],
    )
    device = inv.Sun2000("test.invalid", wait=0, retries=2, retry_delay=0)
    assert device.connect()

    def fail_connect():
        raise OSError("link down")

    clients[0].connect = fail_connect
    with pytest.raises(FakeModbusIOException, match="last"):
        device.read(make_register())
    assert len(clients[0].read_calls) == 2


@pytest.mark.parametrize("raw, expected", [(120, "active"), (121, "undefined")])
def test_mapping_preserves_scaled_integer_keys_without_rounding(
    monkeypatch, raw, expected
):
    clients = install_fake_client(
        monkeypatch,
        read_results=[
            FakeResponse(datatypes.encode(raw, datatypes.DataType.UINT16_BE))
        ],
    )
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0)
    clients[0]._open = True
    register = make_register(gain=10, mapping={12: "active"})
    assert inverter.read_formatted(register) == expected


def test_gain_rejects_a_text_response_instead_of_coercing_it(monkeypatch):
    install_fake_client(monkeypatch)
    inverter = inv.Sun2000("inverter.local", wait=0, retry_delay=0)
    monkeypatch.setattr(inverter, "read_raw_value", lambda *a, **kw: "100")
    with pytest.raises(ValueError, match="numeric register"):
        inverter.read(make_register(gain=10))


def test_connection_key_tracks_client_endpoint_and_socket_identity(monkeypatch):
    clients = install_fake_client(monkeypatch)
    device = inv.Sun2000("lab.invalid", port=1502, modbus_unit=7)
    client = clients[0]
    client.socket = first = object()
    assert device.connection_key == ("lab.invalid", 1502, 7, first)
    client.port = 502
    client.socket = second = object()
    assert device.connection_key == ("lab.invalid", 502, 7, second)
    client.socket = None
    assert device.connection_key[-1] is None
