"""Read and dispatch only through an in-memory inverter or the paired lab dongle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from simulate_smart_dongle import LAB_SERIAL

if TYPE_CHECKING:
    from ess_inverter import SimulatedInverter
    from simulate_smart_dongle import _Client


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
