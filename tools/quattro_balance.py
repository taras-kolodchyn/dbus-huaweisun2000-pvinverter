"""One-second grid-connected VE.Bus model for the private ESS controller lab."""

from dataclasses import dataclass
import math

from simulate_home_day import CAPACITY_WS, CHARGER_A, converters

DC_V = 51.0
DISCHARGE_A = 320.0
ETA = 0.95
PHASES = tuple(f"/Hub4/L{i}/AcPowerSetpoint" for i in (1, 2, 3))
ZERO = (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Flow:
    grid: tuple
    active_in: tuple
    output: tuple
    converter: tuple
    battery: float
    loss: float
    transfer: float
    error: float


def balance(mode, position, loads, pv, targets=None, discharge=DC_V * DISCHARGE_A):
    """AC input targets are positive for import. The full battery cannot charge."""
    if mode not in (1, 2) or position not in (1, 2):
        raise ValueError("Expected Total or Per Phase and AC-Out or AC-In 2")
    if len(loads) != 3 or any(
        not math.isfinite(w) or w < 0 for w in (*loads, pv, discharge)
    ):
        raise ValueError("Expected three loads, generation and discharge limit in W")
    output = tuple(w - (pv / 3 if position == 1 else 0) for w in loads)
    requested = ZERO
    if targets is not None:
        if len(targets) != 3 or not all(map(math.isfinite, targets)):
            raise ValueError("Expected three finite AC input setpoints")
        requested = tuple(w - target for w, target in zip(output, targets))
        if mode == 1:
            requested = (sum(requested) / 3,) * 3
    ac, battery, loss, _ = converters(requested, ETA, 0, discharge, 0, CHARGER_A * DC_V)
    active = tuple(w - supplied for w, supplied in zip(output, ac))
    grid = tuple(w - (pv / 3 if position == 2 else 0) for w in active)
    transfer = sum(max(-w, 0) for w in ac) * ETA
    error = sum(grid) + pv - sum(loads) - battery - loss
    if abs(error) > 1e-6 or not -discharge - 1e-6 <= battery <= 1e-6:
        raise ArithmeticError("AC/DC imbalance or battery limit violation")
    return Flow(grid, active, output, ac, battery, loss, transfer, error)


class QuattroBank:
    """Hold the most recent complete set until the lab's five-second timeout."""

    def __init__(self):
        self.energy_ws = CAPACITY_WS
        self.commands = []
        self.pending = {}
        self.counts = dict.fromkeys(PHASES, 0)
        self.active_ticks = 0
        self.active = False

    @property
    def soc(self):
        return self.energy_ws * 100 / CAPACITY_WS

    def receive(self, tick, path, value):
        self.counts[path] += 1
        if path in self.pending or any(t != tick for t, _ in self.pending.values()):
            self.pending.clear()
        self.pending[path] = (tick, value)
        if len(self.pending) == 3:
            self.commands.append((tick, tuple(self.pending[p][1] for p in PHASES)))
            self.pending.clear()

    def step(self, tick, mode, position, loads, pv):
        targets = None
        self.active = bool(self.commands and 0 <= tick - self.commands[-1][0] < 5)
        if self.active:
            targets = self.commands[-1][1]
            self.active_ticks += 1
        discharge = min(DC_V * DISCHARGE_A, max(0, self.energy_ws - 0.2 * CAPACITY_WS))
        self.discharge_limit = discharge
        flow = balance(mode, position, loads, pv, targets, discharge)
        self.energy_ws += flow.battery
        return flow


def summarize(frames):
    """Integrate one second per frame, keeping net and individual exports separate."""
    return {
        "net_export_wh": round(sum(max(-sum(f.grid), 0) for f in frames) / 3600, 4),
        "phase_export_wh": [
            round(sum(max(-f.grid[i], 0) for f in frames) / 3600, 4) for i in range(3)
        ],
        "dc_transfer_wh": round(sum(f.transfer for f in frames) / 3600, 4),
        "battery_discharge_wh": round(-sum(f.battery for f in frames) / 3600, 4),
        "loss_wh": round(sum(f.loss for f in frames) / 3600, 4),
        "max_balance_error_w": max(abs(f.error) for f in frames),
    }
