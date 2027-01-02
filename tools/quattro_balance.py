"""One-second grid-connected VE.Bus model for the private ESS controller lab."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from simulate_home_day import CAPACITY_WS as CAPACITY_WS, CHARGER_A, converters

if TYPE_CHECKING:
    from collections.abc import Sequence
    from simulation_types import Phases, Row

DC_V = 51.0
DISCHARGE_A = 320.0
ETA = 0.95
PHASES = tuple(f"/Hub4/L{i}/AcPowerSetpoint" for i in (1, 2, 3))
ZERO = (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Flow:
    grid: Phases
    active_in: Phases
    output: Phases
    converter: Phases
    battery: float
    loss: float
    transfer: float
    error: float
    mppt: float = 0


def balance(
    mode: int,
    position: int,
    loads: Phases,
    pv: float,
    targets: Phases | None = None,
    discharge: float = DC_V * DISCHARGE_A,
    *,
    charge: float = 0,
    mppt: float = 0,
    priority: str = "mppt",
    eta: float = ETA,
) -> Flow:
    """AC input targets are positive for import. DC limits are in watts."""
    if type(eta) not in (float, int) or not 0.8 <= eta <= 1:
        raise ValueError("Expected model efficiency between 0.8 and 1")
    if mode not in (1, 2) or position not in (1, 2):
        raise ValueError("Expected Total or Per Phase and AC-Out or AC-In 2")
    if len(loads) != 3 or any(
        type(w) not in (float, int) or not math.isfinite(w) or w < 0
        for w in (*loads, pv, discharge, charge, mppt)
    ):
        raise ValueError("Expected three loads, generation and discharge limit in W")
    output = tuple(w - (pv / 3 if position == 1 else 0) for w in loads)
    requested: Phases = ZERO
    if targets is not None:
        if len(targets) != 3 or not all(map(math.isfinite, targets)):
            raise ValueError("Expected three finite AC input setpoints")
        requested = tuple(w - target for w, target in zip(output, targets))
        if mode == 1:
            requested = (sum(requested) / 3,) * 3
    ac, battery, loss, used = converters(
        requested, eta, charge, discharge, mppt, CHARGER_A * DC_V, priority=priority
    )
    active = tuple(w - supplied for w, supplied in zip(output, ac))
    grid = tuple(w - (pv / 3 if position == 2 else 0) for w in active)
    rectified = sum(max(-w, 0) for w in ac) * eta
    transfer = min(rectified, sum(max(w, 0) for w in ac) / eta)
    error = sum(grid) + pv + used - sum(loads) - battery - loss
    if abs(error) > 1e-6 or not -discharge - 1e-6 <= battery <= charge + 1e-6:
        raise ArithmeticError("AC/DC imbalance or battery limit violation")
    return Flow(grid, active, output, ac, battery, loss, transfer, error, used)


class QuattroBank:
    """Hold the most recent complete set until the lab's five-second timeout."""

    commands: list[tuple[int, Phases]]
    pending: dict[str, tuple[int, float]]
    charge_limit: float

    def __init__(self, soc: float = 100, priority: str = "mppt") -> None:
        if type(soc) not in (int, float) or not 20 <= soc <= 100:
            raise ValueError("Expected initial SOC from 20 to 100%")
        if priority not in ("mppt", "ac"):
            raise ValueError("Unknown charging priority")
        self.energy_ws = self.initial_ws = CAPACITY_WS * soc / 100
        self.priority = priority
        self.last_loss = -1
        self.connected = True
        self.commands = []
        self.pending = {}
        self.counts = dict.fromkeys(PHASES, 0)
        self.active_ticks = 0
        self.active = False

    @property
    def soc(self) -> float:
        return self.energy_ws * 100 / CAPACITY_WS

    def receive(self, tick: int, path: str, value: float) -> None:
        self.counts[path] += 1
        if not self.connected:
            return
        if path in self.pending or any(t != tick for t, _ in self.pending.values()):
            self.pending.clear()
        self.pending[path] = (tick, value)
        if len(self.pending) == 3:
            self.commands.append((tick, tuple(self.pending[p][1] for p in PHASES)))
            self.pending.clear()

    def step(
        self,
        tick: int,
        mode: int,
        position: int,
        loads: Phases,
        pv: float,
        *,
        ccl: float | None = 0,
        dcl: float | None = DISCHARGE_A,
        mppt: float | None = 0,
        connected: bool = True,
        eta: float = ETA,
    ) -> Flow:
        if type(connected) is not bool or any(
            (type(w) is not int and type(w) is not float)
            or not math.isfinite(w)
            or w < 0
            for w in (ccl, dcl, mppt)
        ):
            raise ValueError("Invalid BMS or MPPT input")
        self.connected = connected
        if not connected:
            self.pending.clear()
            self.last_loss = tick
            ccl = dcl = mppt = 0
        targets = None
        self.active = bool(
            self.commands
            and self.commands[-1][0] > self.last_loss
            and 0 <= tick - self.commands[-1][0] < 5
        )
        if self.active:
            targets = self.commands[-1][1]
            self.active_ticks += 1
        assert dcl is not None
        self.discharge_limit = min(
            DC_V * min(dcl, DISCHARGE_A), max(0, self.energy_ws - 0.2 * CAPACITY_WS)
        )
        assert ccl is not None and mppt is not None
        self.charge_limit = min(DC_V * ccl, max(0, CAPACITY_WS - self.energy_ws))
        flow = balance(
            mode,
            position,
            loads,
            pv,
            targets,
            self.discharge_limit,
            charge=self.charge_limit,
            mppt=mppt,
            priority=self.priority,
            eta=eta,
        )
        self.energy_ws += flow.battery
        return flow


def summarize(frames: Sequence[Flow]) -> Row:
    """Integrate one second per frame, keeping net and individual exports separate."""
    return {
        "net_export_wh": round(sum(max(-sum(f.grid), 0) for f in frames) / 3600, 4),
        "phase_export_wh": [
            round(sum(max(-f.grid[i], 0) for f in frames) / 3600, 4) for i in range(3)
        ],
        "dc_transfer_wh": round(sum(f.transfer for f in frames) / 3600, 4),
        "battery_discharge_wh": round(
            sum(max(0, -f.battery) for f in frames) / 3600, 4
        ),
        "battery_charge_wh": round(sum(max(0, f.battery) for f in frames) / 3600, 4),
        "mppt_wh": round(sum(f.mppt for f in frames) / 3600, 4),
        "loss_wh": round(sum(f.loss for f in frames) / 3600, 4),
        "max_balance_error_w": max(abs(f.error) for f in frames),
    }
