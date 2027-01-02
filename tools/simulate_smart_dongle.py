"""A paired loopback-only Modbus TCP fixture for a synthetic 30 kW SUN2000.

The listener closes before the first request. Only the two sockets created in
private_dongle() participate. Register semantics are simulation assumptions.
"""

from __future__ import annotations

import socket
import socketserver
import struct
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING

from ess_watchdog import TIMER_MODES as TIMER_MODES
from ess_watchdog import DEVICE_TIMERS as DEVICE_TIMERS
from ess_inverter import SimulatedInverter

if TYPE_CHECKING:
    from collections.abc import Iterator
    from io import BufferedIOBase
    from typing import BinaryIO
    from simulation_types import Row

RATING = 30000
WORDS = {
    30015: 10,
    30075: 2,
    32080: 2,
    40125: 1,
    40126: 2,
    42014: 1,
    42017: 2,
    42019: 2,
}
# The timing lab can opt into exactly two complete, contiguous FC03 ranges.
# Keep the FC16 allowlist and the single-register API independent of these.
READ_BLOCKS = {
    (40125, 3): (struct.Struct(">HI"), (40125, 40126)),
    (42014, 7): (struct.Struct(">HIII"), (42014, 42015, 42017, 42019)),
}
LAB_SERIAL = int.from_bytes(b"LAB-SUN2000-00000001", "big")
MBAP = struct.Struct(">HHHB")
UNIT = 1


class _Registers:
    frozen_until: float
    missing_limit_until: float
    offline_until: float
    tripped_until: float
    second: float
    pending: int | None

    def __init__(
        self,
        ceiling: int,
        available: int,
        gradient: float,
        device_ttl: int,
        retained_limit: bool,
        delay: int,
        timer_mode: str = "write",
        response_delay: float = 0,
        ramp_mode: str = "restart",
    ) -> None:
        if not (
            type(ceiling) is int
            and 0 <= ceiling <= RATING
            and type(available) is int
            and gradient in (0.5, 5)
            and type(device_ttl) is int
            and device_ttl in (0, *DEVICE_TIMERS)
            and type(delay) is int
            and 1 <= delay <= 60
            and timer_mode in TIMER_MODES
            and (not retained_limit or timer_mode in ("write", "retain"))
            and type(response_delay) is int
            and 0 <= response_delay <= 10
        ):
            raise ValueError("Invalid simulated dongle settings")
        self.plant = SimulatedInverter(
            RATING,
            ceiling,
            available,
            gradient,
            readback_delay=delay,
            response_delay=response_delay,
            ramp_mode=ramp_mode,
            device_ttl=device_ttl,
        )
        self.available = available
        self.retained = retained_limit
        self.timer_mode = "retain" if retained_limit else timer_mode
        self.link_down = False
        self.values = {
            30015: LAB_SERIAL,
            30075: RATING,
            40125: 1000,
            42014: 1,
            42015: 0,  # Reactive gradient, carried only inside the FC03 block.
            42017: int(gradient * 1000),
            42019: device_ttl,
        }
        self.second = 0
        self.pending = None
        self.refuse = False
        self.offline_until = self.tripped_until = self.frozen_until = 0
        self.missing_limit_until = 0
        self.accepted = 0

    def inject(self, event: str, value: float) -> None:
        """Apply a lab event between synchronous exchanges, before this tick."""
        if self.pending is not None or type(value) is not int:
            raise ValueError("Expected an integer event before any watt write")
        plant = self.plant
        if event == "sun":
            if not 0 <= value <= RATING:
                raise ValueError("Invalid synthetic solar availability")
            self.available = value
            plant.power = min(plant.power, value)
            return
        if event == "ac-output":
            if not 0 <= value <= self.available:
                raise ValueError("Invalid synthetic AC output")
            plant.power = value
            return
        if event == "replace-device":
            if not 0 < value < 1 << 160:
                raise ValueError("Expected a simulated serial number")
            self.values[30015] = value
            return
        if event == "external-limit":
            if not 0 <= value <= plant.ceiling:
                raise ValueError("External watt limit outside the fixture")
            plant.dispatch(self.second, value)
            self.arm_timer()
            plant.visible = value
            plant.visible_at = self.second
            return
        self._inject_fault(event, value)

    def _inject_fault(self, event: str, value: int) -> None:
        plant = self.plant
        if value <= 0:
            raise ValueError("Expected a positive duration in seconds")
        until = self.second + value
        if event == "freeze-ac":
            self.frozen_until = max(self.frozen_until, until)
            return
        if event == "missing-limit":
            self.missing_limit_until = max(self.missing_limit_until, until)
            return
        if event not in ("outage", "dongle-restart", "inverter-restart"):
            raise ValueError("Unknown dongle event")
        self.offline_until = max(self.offline_until, until)
        if not self.link_down and self.timer_mode == "disconnect":
            self.link_down = True
            self.arm_timer()
        if event == "inverter-restart":
            self.tripped_until = max(self.tripped_until, until)
            plant.power = 0
            if not self.retained:
                plant.limit = plant.visible = plant.ceiling
                plant.expires = None

    def arm_timer(self) -> None:
        plant = self.plant
        ttl = self.values[42019]
        armed = self.timer_mode in ("read", "write") or (
            self.timer_mode == "disconnect" and self.link_down
        )
        plant.expires = (
            self.second + ttl if armed and ttl and plant.limit < plant.ceiling else None
        )

    def advance(self) -> None:
        plant = self.plant
        plant.available = min(self.available, self.percent_limit)
        plant.ramp = RATING * self.values[42017] / 100000
        plant.device_ttl = self.values[42019]
        plant.retained_limit = self.timer_mode == "retain" or plant.device_ttl == 0
        if self.second < max(self.frozen_until, self.tripped_until):
            # Command acceptance and timer expiry still run with AC stopped.
            plant.dispatch(self.second, self.pending)
        else:
            plant.advance(self.second, self.pending)
        if self.pending is not None:
            self.arm_timer()
        self.pending = None
        self.second += 1
        plant.observe(self.second)

    @property
    def percent_limit(self) -> int:
        return RATING * self.values[40125] // 1000

    def read(self, address: int) -> int:
        if address == 40126:
            return min(self.plant.visible, self.percent_limit)
        if address == 32080:
            return int(self.plant.power)
        return self.values[address]

    def write(self, address: int, value: int) -> int:
        if self.refuse:
            self.refuse = False
            return 4
        if address in (40125, 40126) and not self.values[42014]:
            return 3
        if address == 40126:
            if value > self.plant.ceiling:
                return 3
            self.pending = value
            self.accepted += 1
            return 0
        ranges = {
            40125: range(1001),
            42014: (0, 1),
            42017: (500, 5000),
            42019: (0, *DEVICE_TIMERS),
        }
        if address not in ranges:
            return 2
        if value not in ranges[address]:
            return 3
        if address == 42014 and value == 0:
            # Disable discards the transient watt command, preserving 40125.
            self.pending = None
            self.plant.limit = self.plant.visible = self.plant.ceiling
            self.plant.expires = None
        self.values[address] = value
        return 0

    def respond(self, pdu: bytes) -> bytes:
        function = pdu[0]
        if function not in (3, 16):
            return bytes([function | 128, 1])
        if len(pdu) < 5:
            return bytes([function | 128, 3])
        address, count = struct.unpack(">HH", pdu[1:5])
        if function == 3:
            return self._read_response(pdu, address, count)
        if WORDS.get(address) != count:
            return bytes([144, 2])
        size = count * 2
        if len(pdu) != 6 + size or pdu[5] != size:
            return bytes([144, 3])
        error = self.write(address, int.from_bytes(pdu[6:], "big"))
        if not error and self.link_down:
            self.link_down = False
            self.arm_timer()
        return bytes([144, error]) if error else pdu[:5]

    def _read_response(self, pdu: bytes, address: int, count: int) -> bytes:
        block = READ_BLOCKS.get((address, count))
        if block is None:
            if WORDS.get(address) != count:
                return bytes([131, 2])
            fields: tuple[int, ...] = (address,)
        else:
            layout, fields = block
        if len(pdu) != 5:
            return bytes([131, 3])
        if 40126 in fields and self.second < self.missing_limit_until:
            return bytes([131, 4])
        if self.timer_mode == "read" or self.link_down:
            self.link_down = False
            self.arm_timer()
        payload = (
            layout.pack(*(self.read(key) for key in fields))
            if block
            else self.read(address).to_bytes(count * 2, "big")
        )
        return bytes([3, count * 2]) + payload


def _frame(transaction: int, pdu: bytes) -> bytes:
    return MBAP.pack(transaction, 0, len(pdu) + 1, UNIT) + pdu


def _receive(stream: BinaryIO | BufferedIOBase) -> tuple[int, bytes]:
    header = stream.read(MBAP.size)
    if len(header) != MBAP.size:
        raise ConnectionError("Missing Modbus header")
    transaction, protocol, length, unit = MBAP.unpack(header)
    if protocol or unit != UNIT or not 2 <= length <= 254:
        raise ConnectionError("Invalid Modbus header")
    pdu = stream.read(length - 1)
    if len(pdu) != length - 1:
        raise ConnectionError("Truncated Modbus payload")
    return transaction, pdu


class _Server(socketserver.TCPServer):
    registers: _Registers


class _Handler(socketserver.StreamRequestHandler):
    server: _Server
    timeout = 10

    def handle(self) -> None:
        try:
            while True:
                transaction, request = _receive(self.rfile)
                response = self.server.registers.respond(request)
                self.wfile.write(_frame(transaction, response))
        except OSError:
            return


class _Client:
    def __init__(
        self, connection: socket.socket, stream: BinaryIO, registers: _Registers
    ) -> None:
        self._connection = connection
        self._stream = stream
        self._registers = registers
        self._transaction = 0
        self._lose_ack = False

    def _exchange(self, request: bytes) -> bytes:
        if self._registers.second < self._registers.offline_until:
            raise ConnectionError("Simulated dongle unavailable")
        self._transaction = (self._transaction + 1) & 0xFFFF
        self._connection.sendall(_frame(self._transaction, request))
        transaction, response = _receive(self._stream)
        if self._transaction != transaction:
            raise ConnectionError("Unexpected transaction ID")
        if response[0] == request[0] | 128 and len(response) == 2:
            raise OSError(f"Simulated Modbus exception {response[1]}")
        return response

    def read(self, address: int) -> int:
        count = WORDS[address]
        response = self._exchange(struct.pack(">BHH", 3, address, count))
        if response[:2] != bytes([3, count * 2]) or len(response) != 2 + count * 2:
            raise ConnectionError("Invalid read response")
        return int.from_bytes(response[2:], "big")

    def write(self, address: int, value: int) -> bool:
        count = WORDS[address]
        if type(value) is not int or not 0 <= value < 1 << (16 * count):
            raise ValueError("Expected an unsigned register value")
        header = struct.pack(">BHHB", 16, address, count, count * 2)
        response = self._exchange(header + value.to_bytes(count * 2, "big"))
        if response != header[:5]:
            raise ConnectionError("Invalid acknowledgement")
        if self._lose_ack:
            # Discard a successful reply at the client boundary. Do not retry.
            self._lose_ack = False
            raise TimeoutError("Simulated lost write acknowledgement")
        return True

    def advance(self) -> None:
        """Advance one virtual second after synchronous Modbus exchanges."""
        self._registers.advance()

    def inject(self, event: str, value: float) -> None:
        """Inject virtual seconds of a fault or an external limit in watts."""
        self._registers.inject(event, value)
        if event in ("dongle-restart", "inverter-restart"):
            self._lose_ack = self._registers.refuse = False

    def snapshot(self) -> Row:
        """Ground truth for assertions only. Never supply it to a controller."""
        r = self._registers
        return dict(
            limit_w=min(r.plant.limit, r.percent_limit),
            power_w=int(r.plant.power),
            accepted=r.accepted,
        )

    def fail_next_write(self, mode: str) -> None:
        if mode not in ("refuse", "lost-ack"):
            raise ValueError("Unknown simulated fault")
        self._registers.refuse = mode == "refuse"
        self._lose_ack = mode == "lost-ack"


@contextmanager
def private_dongle(
    *,
    ceiling: int = RATING,
    available: int = 12000,
    gradient: float = 0.5,
    device_ttl: int = 10,
    retained_limit: bool = False,
    readback_delay: int = 1,
    timer_mode: str = "write",
    response_delay: float = 0,
) -> Iterator[_Client]:
    """Pair two local TCP sockets and close the listener before starting Modbus."""
    registers = _Registers(
        ceiling,
        available,
        gradient,
        device_ttl,
        retained_limit,
        readback_delay,
        timer_mode,
        response_delay,
    )
    with _paired(registers) as client:
        yield client


@contextmanager
def _paired(registers: _Registers) -> Iterator[_Client]:
    """Open a fresh loopback session while preserving simulated device state."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(3)
        with _Server(("127.0.0.1", 0), _Handler) as server:
            server.registers = registers
            server.socket.settimeout(3)
            client.connect(server.server_address)
            peer, address = server.get_request()
        with peer, client.makefile("rb") as stream:
            if address != client.getsockname():
                raise ConnectionError("Unexpected peer on private Modbus connection")
            worker = threading.Thread(
                target=server.finish_request, args=(peer, address), daemon=True
            )
            worker.start()
            try:
                yield _Client(client, stream, registers)
            finally:
                client.shutdown(socket.SHUT_WR)
                worker.join(timeout=3)
