"""Clock-driven poll transitions. No D-Bus, scheduling or transport side effects."""

from dataclasses import dataclass
from enum import Enum, auto

from .power_shadow import MAX_AGE

# Allow ordinary timeouts and long retry chains to drain without replacing
# the process. This deadline never extends the 12 s measurement lifetime.
MAX_DRAIN_AGE = 300


class ModbusStall(TimeoutError):
    """A running operation still owns the transport past the hard deadline."""


class Phase(Enum):
    IDLE = auto()
    ACTIVE = auto()
    REPORTED = auto()  # Previous PV expired while the next read is still usable.
    DRAINING = auto()  # Worker owns the socket, but its result must be discarded.


class Expiry(Enum):
    PAIR = auto()
    PV = auto()
    CYCLE = auto()
    READ_FAILED = auto()


def expired(start: float | None, now: float) -> bool:
    return start is not None and not 0 <= now - start <= MAX_AGE


@dataclass
class PollWatchdog:
    phase: Phase = Phase.IDLE
    started: float | None = None
    pv_start: float | None = None
    meter_start: float | None = None

    def begin(self, now: float) -> bool:
        if self.phase is not Phase.IDLE:
            return False
        self.started = now
        self.phase = Phase.ACTIVE
        return True

    def finish(self) -> None:
        self.started = None
        self.phase = Phase.IDLE

    def stalled(self, now: float) -> bool:
        return self.started is not None and now > self.started + MAX_DRAIN_AGE

    def failed(self, event: Expiry) -> bool:
        """Consume the failure once, even if the read fails after a stale tick."""
        self.pv_start = self.meter_start = None
        count = self.phase is not Phase.REPORTED
        if event is Expiry.CYCLE:
            self.phase = Phase.DRAINING
        elif self.phase is Phase.ACTIVE:
            self.phase = Phase.REPORTED
        return count

    def check(self, now: float, interval_ms: int) -> Expiry | None:
        if self.phase is Phase.DRAINING:
            return None
        if expired(self.started, now):
            return Expiry.CYCLE
        if interval_ms < MAX_AGE * 1000 and expired(self.pv_start, now):
            return Expiry.PV
        if expired(self.meter_start, now):
            self.meter_start = None
            return Expiry.PAIR
        return None
