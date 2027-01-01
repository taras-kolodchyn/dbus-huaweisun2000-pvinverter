"""Offline SOC trajectory and cost accounting for the one-second house model."""

from dataclasses import dataclass
import json
from math import isfinite

from quattro_balance import CAPACITY_WS, ETA

DAY = 86400
WEAR = 1.19


def number(value):
    return type(value) in (int, float) and isfinite(value)


@dataclass(frozen=True)
class Slot:
    end_s: int
    target_soc: float
    buy: float
    sell: float


class Schedule:
    """Daily end targets. Times are seconds since synthetic or UTC midnight."""

    def __init__(self, rows, floor):
        if not isinstance(rows, list) or not rows:
            raise ValueError("Expected a nonempty array of dispatch slots")
        self.slots = []
        start = 0
        for row in rows:
            if not isinstance(row, dict) or set(row) != set(Slot.__annotations__):
                raise ValueError("Expected end_s, target_soc, buy and sell")
            slot = Slot(**row)
            if not (
                type(slot.end_s) is int
                and start < slot.end_s <= DAY
                and number(slot.target_soc)
                and floor <= slot.target_soc <= 100
                and all(number(p) and 0 <= p <= 1000 for p in (slot.buy, slot.sell))
            ):
                raise ValueError("Invalid slot boundary, SOC or tariff")
            self.slots.append(slot)
            start = slot.end_s
        if start != DAY:
            raise ValueError("Dispatch schedule must cover 86400 seconds")

    @classmethod
    def read(cls, path, floor):
        return cls(json.loads(path.read_text(encoding="utf-8")), floor)

    def at(self, time):
        second = int(time) % DAY
        for slot in self.slots:
            if second < slot.end_s:
                return slot, slot.end_s - second


def dispatch(x, ws, slot, remaining, pv, charge, discharge):
    """Pace towards an end SOC. No battery sales. Surplus solar may overshoot."""
    dc = (CAPACITY_WS * slot.target_soc / 100 - ws) / remaining
    dc = max(-discharge, min(dc, charge))
    # AC contribution needed after available DC solar. Avoid forcing a grid
    # export when the house cannot absorb the requested discharge.
    delta = dc - x.mppt
    ac = delta / ETA if delta > 0 else delta * ETA
    target = max(0, sum(x.loads) - pv + ac)
    return dc, (target / 3,) * 3, min(discharge, max(0, -dc))


class Bill:
    def __init__(self):
        self.buy = self.sell = self.wear = self.topup = self.topup_wh = 0
        self.error_ws = 0
        self.ends = []

    def tick(self, x, slot, remaining, watts, soc, goal):
        self.buy += watts["grid_import"] * slot.buy / 3600000
        self.sell += watts["export"] * slot.sell / 3600000
        self.wear += watts["discharge"] * WEAR / 3600000
        if goal is not None:
            self.error_ws += abs(goal - (watts["charge"] - watts["discharge"]))
        if remaining == 1:
            self.ends.append(dict(time=x.time, target_soc=slot.target_soc, soc=soc))

    def match(self, gap_ws, price):
        # Accounting adjustment only. No fictitious power in the energy ledger.
        ac_wh = max(0, gap_ws) / (3600 * ETA)
        self.topup_wh += ac_wh
        self.topup += ac_wh * price / 1000

    def report(self):
        cost = self.buy - self.sell + self.wear
        return dict(
            import_uah=self.buy,
            credit_uah=self.sell,
            wear_uah=self.wear,
            cost_uah=cost,
            equalization_import_wh=self.topup_wh,
            equalization_uah=self.topup,
            matched_cost_uah=cost + self.topup,
            tracking_error_wh=self.error_ws / 3600,
            slot_ends=self.ends,
        )
