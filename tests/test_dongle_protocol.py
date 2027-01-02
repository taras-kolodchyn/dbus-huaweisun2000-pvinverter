"""Validate the simulator's reply handling using only local byte streams."""

from io import BytesIO
from pathlib import Path
import struct
import sys
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from simulate_smart_dongle import _Client, _Registers, _frame  # noqa: E402
from simulate_dongle_latency import Exchange  # noqa: E402


@pytest.fixture
def registers():
    return _Registers(30000, 12000, 0.5, 10, False, 1, timer_mode="disconnect")


@pytest.mark.parametrize(
    "event,value",
    [
        ("sun", -1),
        ("sun", 30001),
        ("ac-output", 12001),
        ("replace-device", 0),
        ("replace-device", 1 << 160),
    ],
)
def test_bad_plant_event_preserves_identity_and_last_power(registers, event, value):
    original = registers.read(30015)
    with pytest.raises(ValueError):
        registers.inject(event, value)
    assert registers.read(30015) == original
    assert registers.read(32080) == registers.available == 12000


@pytest.mark.parametrize(
    "tx,pdu,issue",
    [
        (2, struct.pack(">BBI", 3, 4, 8000), "transaction ID"),
        (1, struct.pack(">BBI", 3, 2, 8000), "read response"),
        (1, struct.pack(">BBH", 3, 4, 8000), "read response"),
    ],
)
def test_invalid_read_has_no_usable_result_or_silent_retry(registers, tx, pdu, issue):
    wire = Mock()
    client = _Client(wire, BytesIO(_frame(tx, pdu)), registers)
    with pytest.raises(ConnectionError, match=issue):
        client.read(40126)
    wire.sendall.assert_called_once()


@pytest.mark.parametrize("address,count", [(40125, 2), (40126, 1)])
def test_mismatched_write_echo_is_not_confirmation(registers, address, count):
    wire = Mock()
    echo = struct.pack(">BHH", 16, address, count)
    client = _Client(wire, BytesIO(_frame(1, echo)), registers)
    with pytest.raises(ConnectionError, match="acknowledgement"):
        client.write(40126, 8000)
    wire.sendall.assert_called_once()


def test_malformed_block_read_does_not_cancel_disconnect_timer(registers):
    registers.write(40126, 8000)
    registers.advance()
    registers.inject("outage", 1)
    registers.advance()
    deadline = registers.plant.expires
    assert deadline is not None
    bad = struct.pack(">BHHB", 3, 40125, 3, 0)
    assert registers.respond(bad) == bytes([0x83, 3])
    assert registers.link_down and registers.plant.expires == deadline
    # In this model a valid FC16 may be the first exchange after reconnect.
    write = struct.pack(">BHHBI", 16, 40126, 2, 4, 6000)
    assert registers.respond(write) == write[:5]
    assert not registers.link_down and registers.plant.expires is None
    for _ in range(12):
        registers.advance()
    assert registers.read(40126) == 6000


def test_unknown_fault_is_rejected_before_any_exchange(registers):
    wire = Mock()
    client = _Client(wire, BytesIO(), registers)
    with pytest.raises(ValueError, match="Unknown simulated fault"):
        client.fail_next_write("unknown")
    wire.sendall.assert_not_called()
    assert not registers.refuse


@pytest.mark.parametrize("watts", [-1, 30001, True, 9000.5])
def test_invalid_cut_cannot_be_encoded(watts):
    with pytest.raises(ValueError, match="watt limit"):
        Exchange("urgent", 0, 1, 0, 200, watts).request()
