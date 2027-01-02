"""Optional inventory of seven holding registers. Never authorize control."""

from __future__ import annotations

import time
from collections.abc import Callable

from .telemetry import Row, RangeReader

Outcome = tuple[str, float | None]
ROOT = "/Diagnostics/PowerReadiness/"
# Address, number of 16-bit words, divisor, highest plausible raw value.
# 42143 stays raw. Readability does not establish the model's enum mapping.
REGISTERS = {
    40125: (1, 10, 1000),
    40126: (2, 1, None),
    42014: (1, 1, 1),
    42017: (2, 1000, 1000000),
    42019: (2, 1, 86400),
    45086: (1, 1, 1),
    42143: (1, 1, None),
}
INTERVAL = 5
RESCAN = 300


def empty(state: str = "waiting") -> Row:
    row: Row = dict(
        State=state, Reasons=state, LastUpdateTimestamp=None, ControlEnabled=0
    )
    for address in REGISTERS:
        row[f"R{address}/Status"] = "unknown"
        row[f"R{address}/Value"] = None
    return row


def read_register(read_range: RangeReader, address: int, rating: float) -> Outcome:
    words, divisor, maximum = REGISTERS[address]
    high: float | None = rating if address == 40126 else maximum
    try:
        data = read_range(address, quantity=words, retries=1, retry_delay=0)
    except Exception as exc:
        # Only the driver's validated FC03 illegal-address reply is unsupported.
        if (
            getattr(exc, "function_code", None) == 0x83
            and getattr(exc, "exception_code", None) == 2
        ):
            return "unsupported", None
        return "read-error", None
    if not isinstance(data, (bytes, bytearray)) or len(data) != 2 * words:
        return "invalid", None
    raw = int.from_bytes(data, "big")
    if (
        raw == (1 << (words * 16)) - 1
        or (high is not None and raw > high)
        or (address == 42017 and raw < 100)
    ):
        return "invalid", None
    return "readable", raw if divisor == 1 else raw / divisor


def verdict(row: Row, rating: float) -> None:
    """Distinguish known blockers from behavior FC03 alone cannot verify."""
    reasons = [
        f"{addr}-{row[f'R{addr}/Status']}"
        for addr in REGISTERS
        if row[f"R{addr}/Status"] != "readable"
    ]
    if row["R42014/Value"] == 0:
        reasons.append("scheduling-disabled")
    duration = row["R42019/Value"]
    if duration == 0:
        reasons.append("no-expiry")
    elif duration is not None and duration > 60:
        reasons.append("expiry-over-60s")
    if row["R40125/Value"] not in (None, 100) or row["R40126/Value"] not in (
        None,
        rating,
    ):
        reasons.append("existing-limit")
    row["State"] = "blocked" if reasons else "unverified"
    reasons.extend(
        ("write-unverified", "fallback-unverified", "42143-mapping-unverified")
    )
    row["Reasons"] = ",".join(reasons)


class PowerProbe:
    """One FC03 after a PV cycle, on the same serial worker as PV and meter."""

    def __init__(
        self, read_range: RangeReader, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.read_range = read_range
        self.clock = clock
        self.reset()

    def reset(self) -> None:
        self.rating: float | None = None
        self.due = 0.0
        self.index = 0
        self.row = empty()

    def poll(self, rating: float | None) -> Row | None:
        if (
            (type(rating) is not int and type(rating) is not float)
            or not 0 < rating < 2**31
            or int(rating) != rating
        ):
            self.reset()
            return empty("unavailable")
        if rating != self.rating:
            self.reset()
            self.rating = rating
        if self.clock() < self.due:
            return None
        if self.index == 0:
            self.row = empty("scanning")
        address = tuple(REGISTERS)[self.index]
        status, value = read_register(self.read_range, address, rating)
        self.row[f"R{address}/Status"] = status
        self.row[f"R{address}/Value"] = value
        self.row["LastUpdateTimestamp"] = time.time()
        self.index = (self.index + 1) % len(REGISTERS)
        self.due = self.clock() + (INTERVAL if self.index else RESCAN)
        if self.index == 0:
            verdict(self.row, rating)
        return self.row.copy()
