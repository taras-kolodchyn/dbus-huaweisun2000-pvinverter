"""Read and dispatch only through an in-memory inverter or the paired lab dongle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ess_supply import RATING
from simulate_smart_dongle import LAB_SERIAL

if TYPE_CHECKING:
    from ess_inverter import SimulatedInverter
    from simulate_smart_dongle import _Client


def validate_transport(
    dongle_guard: bool,
    source_policy: bool,
    readback_delay: int,
    ceiling: int,
    device_ttl: int,
    confirmation_seconds: int,
    release_margin: int | None,
    min_interval: int,
    rise_hold: int | str,
) -> None:
    if dongle_guard and not source_policy:
        raise ValueError("Dongle guard requires source recovery")
    if type(readback_delay) is not int or not 1 <= readback_delay <= 60:
        raise ValueError("Expected a readback delay of 1 to 60 seconds")
    if source_policy:
        if ceiling != RATING or not device_ttl:
            raise ValueError("Source lab requires the rated ceiling and a timer")
        if (confirmation_seconds, release_margin, min_interval, rise_hold) != (
            3,
            None,
            3,
            30,
        ):
            raise ValueError("Source mode uses its own fixed planner settings")


def observe(
    inverter: SimulatedInverter,
    dongle: _Client | None,
    second: int,
    online: bool,
    guard: bool,
) -> tuple[bool, bool, int | None, float | None]:
    identity_ok = True
    readback = power = None
    if dongle is None:
        observed = inverter.observe(second)
        readback = observed if online else None
        power = inverter.power
    elif online:
        try:
            power = dongle.read(32080)
            readback = dongle.read(40126)
            if guard and dongle.read(30015) != LAB_SERIAL:
                identity_ok = online = False
                power = readback = None
        except OSError:
            online = False
            power = readback = None
    return online, identity_ok, readback, power


def dispatch(
    dongle: _Client | None, command: int, *, refuse: bool, lost_ack: bool
) -> str:
    outcome = "refused" if refuse else "lost-ack" if lost_ack else "ack"
    if dongle is None:
        return outcome
    if refuse or lost_ack:
        dongle.fail_next_write("refuse" if refuse else "lost-ack")
    try:
        dongle.write(40126, command)
    except TimeoutError:
        return "lost-ack"
    except OSError:
        return "refused"
    return outcome
