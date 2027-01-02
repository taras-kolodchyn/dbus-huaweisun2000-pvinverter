"""Supervised recovery after a Modbus worker stops making progress.

Only used at process boundaries. The active service never polls the filesystem.
The boot-local journal binds automatic starts to one device and bounds attempts
even when discovery itself times out in the replacement process.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import logging
from math import ceil
from pathlib import Path
from time import monotonic, sleep
from typing import TYPE_CHECKING

from . import history
from .device_identity import DeviceIdentity, known
from .samples import number

if TYPE_CHECKING:
    from .lifecycle import Lifecycle
    from .settings import HuaweiSUN2000Settings

LOG = logging.getLogger(__name__)
STATE = Path("/run/dbus-huaweisun2000-pvinverter-recovery.json")
WINDOW = 3600
DELAYS = (5, 30, 120)


@dataclass(frozen=True)
class Recovery:
    expected: DeviceIdentity
    attempts: tuple[float, ...] = ()

    def check_endpoint(self, settings: HuaweiSUN2000Settings) -> None:
        endpoint = tuple(
            settings.get(f"modbus_{key}") for key in ("host", "port", "unit")
        )
        if endpoint != self.expected.endpoint:
            raise ConnectionError("Configured Huawei endpoint changed during recovery")

    def verify(self, discovered: DeviceIdentity) -> None:
        # Discovery already read serial, model and firmware. The first live
        # sample must also confirm any previously measured rating.
        if replace(self.expected, rating=None) != discovered:
            raise ConnectionError("Huawei identity changed during recovery")
        discovered.rating = self.expected.rating

    def save(self) -> None:
        raw = history.encode(dict(version=1, **asdict(self)))
        history.replace_file(STATE, raw)

    def recent(self, now: float) -> tuple[float, ...]:
        return tuple(t for t in self.attempts if t + WINDOW > now)

    def delay(self, now: float) -> float:
        recent = self.recent(now)
        if len(recent) == len(DELAYS):
            return max(DELAYS[-1], recent[0] + WINDOW - now)
        return DELAYS[len(recent)]


def _load() -> Recovery:
    row = history.read_snapshot(STATE, require_checksum=True)
    fields = row["expected"]
    fields["endpoint"] = tuple(fields["endpoint"])
    identity = DeviceIdentity(**fields)
    if not known(identity.serial, identity.model):
        raise ValueError("Missing recovery identity")
    if identity.rating is not None:
        try:
            identity.check_rating(identity.rating, number(identity.rating) is not None)
        except ConnectionError as error:
            raise ValueError("Invalid recovery rating") from error
    stamps = tuple(row["attempts"])
    if len(stamps) > len(DELAYS) or any(
        number(t) is None or not 0 <= t <= monotonic() for t in stamps
    ):
        raise ValueError("Invalid restart times")
    return Recovery(identity, tuple(sorted(stamps)))


def reserve(run: Lifecycle) -> Recovery | None:
    """Charge the attempt before discovery. A stop during cooldown costs nothing."""
    while not run.stopping:
        try:
            return _reserve(run)
        except (
            KeyError,
            OSError,
            TypeError,
            ValueError,
            OverflowError,
            RecursionError,
        ):
            LOG.exception("Recovery journal unavailable, discovery paused for 60s")
            run.run(60000)
    return None


def _reserve(run: Lifecycle) -> Recovery | None:
    try:
        state = _load()
    except FileNotFoundError:
        return None
    delay = state.delay(monotonic())
    LOG.warning("Waiting %.1fs before guarded Huawei discovery", delay)
    deadline = monotonic() + delay
    while not run.stopping:
        now = monotonic()
        if now >= deadline:
            attempt = Recovery(state.expected, (*state.recent(now), now))
            attempt.save()
            return attempt
        run.run(ceil((deadline - now) * 1000))
    return None


def arm(identity: DeviceIdentity, previous: Recovery | None) -> None:
    """Called after shutdown. Never exit into an unguarded automatic restart."""
    state = Recovery(identity, previous.attempts if previous else ())
    while True:
        try:
            state.save()
            return
        except OSError:
            LOG.exception("Cannot save Huawei restart guard, retrying in 60s")
            sleep(60)
