"""Readings and diagnostic fields shared by offline ESS transports."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ess_supply import RATING

if TYPE_CHECKING:
    from ess_ownership import Ownership
    from simulation_types import Row

LIMIT = "/Ac/PowerLimit"
DIAG = "/Diagnostics/PowerLimit/"
PHASE_POWERS = ("/Ac/L1/Power", "/Ac/L2/Power", "/Ac/L3/Power")


def initial_paths(
    ownership: Ownership | None,
    *,
    source_policy: bool,
    check_inputs: bool,
    adaptive: bool,
    forecast: bool,
) -> Row:
    paths: Row = {
        LIMIT: None,
        DIAG + "State": "waiting",
        DIAG + "RequestWatts": None,
        DIAG + "TargetWatts": None,
        DIAG + "CommandWatts": None,
        DIAG + "ReadbackWatts": None,
        DIAG + "DeadlineSecond": None,
        DIAG + "ConfirmedSecond": None,
        DIAG + "FallbackState": "idle",
        DIAG + "CommandCount": 0,
        DIAG + "Transport": "memory",
        DIAG + "Result": "none",
    }
    if ownership:
        paths[DIAG + "Ownership"] = ownership.state
    if source_policy:
        paths[DIAG + "Supply"] = "unknown"
    if check_inputs:
        paths[DIAG + "Evidence"] = "waiting"
        paths[DIAG + "RecoveryCapWatts"] = None
        paths[DIAG + "Recovering"] = False
    if adaptive:
        paths[DIAG + "ReserveWatts"] = None
        paths[DIAG + "ForecastReason"] = "waiting"
    if forecast:
        paths[DIAG + "ForecastStepWatts"] = None
    return paths


def pv_sample(power: float | None) -> Row | None:
    if power is None:
        return None
    return {
        "/Ac/Power": power,
        "/Ac/MaxPower": RATING,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
        "/StatusCode": 7,
        **dict.fromkeys(PHASE_POWERS, power / 3),
    }
