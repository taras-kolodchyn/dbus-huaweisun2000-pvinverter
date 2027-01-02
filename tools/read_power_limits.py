"""Read SUN2000 active power limits over Modbus TCP using only FC03."""

from __future__ import annotations

import argparse
import logging
import socket
import struct
import time

logger = logging.getLogger(__name__)
WORDS = {30000: 15, 40125: 1, 40126: 2}
ERRORS = {
    1: "Illegal function",
    2: "Illegal data address",
    3: "Illegal data value",
    4: "Device failure",
    6: "Device busy",
    10: "Gateway path unavailable",
    11: "No reply from device behind gateway",
}


def exact(conn: socket.socket, size: int) -> bytes:
    data = bytearray()
    deadline = time.monotonic() + 5
    while len(data) < size:
        conn.settimeout(max(0.01, deadline - time.monotonic()))
        chunk = conn.recv(size - len(data))
        if not chunk:
            raise EOFError("peer closed TCP connection")
        data.extend(chunk)
    return bytes(data)


def read(conn: socket.socket, unit: int, tid: int, address: int) -> bytes | None:
    count = WORDS[address]
    conn.sendall(struct.pack(">HHHBBHH", tid, 0, 6, unit, 3, address, count))
    tx, proto, length, uid = struct.unpack(">HHHB", exact(conn, 7))
    if (tx, proto, uid) != (tid, 0, unit) or length not in (3, 3 + 2 * count):
        raise ValueError("Unexpected Modbus header")
    pdu = exact(conn, length - 1)
    if len(pdu) == 2 and pdu[0] == 0x83:
        code = pdu[1]
        logger.warning(
            "%s: FC03 exception %s (%s)", address, code, ERRORS.get(code, "unknown")
        )
        return None
    if pdu[:2] != bytes([3, count * 2]) or len(pdu) != 2 + 2 * count:
        raise ValueError("Unexpected Modbus response")
    return pdu[2:]


def describe(address: int, data: bytes) -> str | None:
    """Return a scaled value or flag a response without a usable limit."""
    if address == 40125:
        tenths = int.from_bytes(data, "big", signed=True)
        if 0 <= tenths <= 1000:
            return f"{tenths / 10:.1f} %"
    elif address == 40126:
        watts = int.from_bytes(data, "big")
        if watts != 0xFFFFFFFF:
            return f"{watts} W"
    return None


def probe(host: str, port: int, unit: int) -> int:
    step = "TCP connect"
    try:
        with socket.create_connection((host, port), timeout=5) as conn:
            time.sleep(2)
            step = "30000 model"
            model = (read(conn, unit, 1, 30000) or b"").strip(b" \x00")
            if not model.startswith(b"SUN2000"):
                raise ValueError("No confirmed SUN2000 response")
            logger.info("Model: %r", model.decode("ascii", "replace"))
            ok = True
            for tid, address in enumerate((40125, 40126), 2):
                step = str(address)
                time.sleep(0.4)
                data = read(conn, unit, tid, address)
                if data is None:
                    ok = False
                    continue
                value = describe(address, data)
                if value is None:
                    ok = False
                    value = "unavailable or outside the expected range"
                logger.info("%s: FC03 OK, raw=0x%s, %s", address, data.hex(), value)
            return 0 if ok else 2
    except (OSError, EOFError, ValueError) as exc:
        logger.error(
            "%s: %s (%s). Remaining reads unconfirmed.", step, type(exc).__name__, exc
        )
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="Dongle address")
    parser.add_argument("--port", type=int, default=502)
    parser.add_argument("--unit", type=int, required=True, help="Inverter unit ID")
    args = parser.parse_args()
    if not 0 <= args.unit <= 247 or not 1 <= args.port <= 65535:
        parser.error("Expected unit 0..247 and port 1..65535")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return probe(args.host, args.port, args.unit)


if __name__ == "__main__":
    raise SystemExit(main())
