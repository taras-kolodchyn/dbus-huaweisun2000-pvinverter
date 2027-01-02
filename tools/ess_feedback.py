"""Grid-only sensitivity study. No I/O, device access or hardware defaults."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ess_forecast import PowerForecast
    from quattro_balance import Flow
    from simulation_types import Phases, Row

ADAPTIVE_MODES = ("adaptive", "placement")
HOLDS = (3, 5, 10, 15, 30)
MAX_REQUEST_GAP = 6  # Stock fixture normally calls SetValue every five seconds.


@dataclass(frozen=True)
class VEBus:
    """One coherent grid-tied observation in the three-Quattro fixture."""

    second: int
    active_input: int  # zero-based VE.Bus input index
    active_in: Phases
    output: Phases
    targets: Phases
    discharge_limit: float
    charge_limit: float = 0
    mppt: float = 0
    priority: str = "mppt"


@dataclass(frozen=True)
class Feedback:
    """Synchronous synthetic site sample. Grid import and battery charge are +."""

    second: int
    position: int
    mode: int
    pv: float
    available: float  # Known only to the synthetic plant.
    grid: Phases
    battery: float
    setpoint: int
    grid_connected: bool
    phase_control: bool
    ve: VEBus | None = None
    soc: float | None = None
    steady_load: bool = False

    def valid(self, now: int, rating: int) -> bool:
        def finite(w: float) -> bool:
            return type(w) in (float, int) and -rating <= w <= rating

        return (
            type(self.second) is int
            and self.second >= 0
            and self.second == now
            and type(self.position) is int
            and self.position in (1, 2)
            and type(self.mode) is int
            and self.mode in (1, 2)
            and self.grid_connected is True
            and self.phase_control is True
            and finite(self.available)
            and finite(self.pv)
            and 0 <= self.pv <= self.available
            and finite(self.battery)
            and finite(self.setpoint)
            and self.setpoint >= 0
            and isinstance(self.grid, tuple)
            and len(self.grid) == 3
            and all(map(finite, self.grid))
        )


def grid_import(mode: int, phases: Phases) -> float:
    return sum(phases) if mode == 1 else 3 * min(phases)


def ac_return_cap(
    sample: Feedback,
    now: int,
    meter_cap: int,
    rating: int,
    *,
    mppt_used: float | None = 0,
    charge: float | None = 0,
) -> int | None:
    """Bound PV replacing measured AC-Out inverter supply after grid return.

    The meter sees residual demand. Only credit converter output that can be
    displaced in the same three-phase model, with unchanged phase targets.
    Return None when the evidence cannot support adaptive recovery.
    A verified meter cap still allows the normal small-step filter to work
    when phase balancing leaves no room for *additional* discharge credit.
    """
    if (
        not isinstance(sample, Feedback)
        or not sample.valid(now, rating)
        or sample.position != 1
        or sample.battery >= 0
        or not isinstance(sample.ve, VEBus)
        or sample.ve.active_input != 1
        or type(charge) not in (float, int)
        or type(mppt_used) not in (float, int)
        or sample.ve.charge_limit != charge
    ):
        return None
    residual = grid_import(sample.mode, sample.grid) - sample.setpoint
    if residual < 0 or meter_cap != int(sample.pv + residual):
        return None
    # Validate VE.Bus vectors and reproduce this exact grid and DC sample
    # before using output power. Even a valid sample may have no safe rise.
    if placement_room(sample, 0, rating, mppt_used=mppt_used) is None:
        return None
    ve = sample.ve
    converter = sum(ve.output) - sum(ve.active_in)
    # Never count DC conversion losses or a phase transfer as extra load.
    credit = min(converter, -sample.battery)
    room = int(
        min(
            rating - sample.pv,
            residual + credit,
            grid_import(sample.mode, ve.output) - sample.setpoint,
        )
    )
    if credit <= 0 or room <= residual:
        return meter_cap
    allowed = placement_room(sample, room, rating)
    return max(meter_cap, int(sample.pv + (allowed or 0)))


def _verified_vebus(sample: Feedback, rating: int) -> VEBus | None:
    if not sample.valid(sample.second, rating):
        return None
    ve = sample.ve
    if not isinstance(ve, VEBus) or (
        type(ve.second) is not int
        or ve.second != sample.second
        or type(ve.active_input) is not int
        or ve.active_input not in (0, 1)
        or (sample.position == 2 and ve.active_input != 1)
        or type(ve.discharge_limit) not in (int, float)
        or not 0 <= ve.discharge_limit <= rating
        or ve.priority not in ("ac", "mppt")
        or any(
            type(w) not in (int, float) or not 0 <= w <= rating
            for w in (ve.charge_limit, ve.mppt)
        )
    ):
        return None
    for row in (ve.active_in, ve.output, ve.targets):
        if (
            not isinstance(row, tuple)
            or len(row) != 3
            or not all(type(w) in (float, int) and -rating <= w <= rating for w in row)
        ):
            return None
    return ve


def placement_room(
    sample: Feedback, room: int, rating: int, *, mppt_used: float | None = None
) -> int | None:
    """Return a whole-watt bound, or None if the topology cannot be verified."""
    # The plant imports the planner via simulate_home_day. Keep the optional
    # simulation dependency out of the base planner's import path.
    from quattro_balance import balance

    ve = _verified_vebus(sample, rating)
    if ve is None:
        return None

    # AC-Out includes the balanced PV injection. AC-In 2 is upstream of VE.Bus.
    pv = sample.pv
    downstream = sample.position == 1
    loads = tuple(w + (pv / 3 if downstream else 0) for w in ve.output)
    if min(loads) < 0:
        return None

    def preview(extra: int) -> Flow:
        return balance(
            sample.mode,
            sample.position,
            loads,
            pv + extra,
            ve.targets,
            ve.discharge_limit,
            charge=ve.charge_limit,
            mppt=ve.mppt,
            priority=ve.priority,
        )

    observed = preview(0)
    if mppt_used is not None and (
        type(mppt_used) not in (float, int)
        or not 0 <= mppt_used <= ve.mppt
        or abs(observed.mppt - mppt_used) > 1e-6
    ):
        return None
    expected = (*observed.grid, *observed.active_in, observed.battery)
    actual = (*sample.grid, *ve.active_in, sample.battery)
    if any(abs(x - y) > 1e-6 for x, y in zip(expected, actual)):
        return None

    if not downstream:
        # The upstream increase immediately subtracts from metered import.
        # Stay within both actual VE.Bus input and the last phase targets.
        # Total controls the sum of the three targets. Combining phase-wise
        # minima would double-count the imbalance between setpoints and AC.
        budget = min(
            grid_import(sample.mode, ve.active_in), grid_import(sample.mode, ve.targets)
        )
        return max(0, min(room, int(budget - pv - sample.setpoint)))

    # A full battery can stop absorbing a phase transfer before the meter
    # margin is exhausted. Check the common DC bus at the candidate power.
    low, high = 0, max(0, room)
    while low < high:
        mid = (low + high + 1) // 2
        if grid_import(sample.mode, preview(mid).grid) >= sample.setpoint:
            low = mid
        else:
            high = mid - 1
    return low


def delay_for(watts: float) -> int:
    """Experimental thresholds for sustained discharge under curtailment."""
    for threshold, delay in ((2000, 3), (1000, 5), (500, 10), (200, 15)):
        if watts >= threshold:
            return delay
    return 30


class ResponseGuard:
    """Only filter actual ESS requests. The existing planner owns the lease."""

    history: deque[tuple[int, int]]
    context: tuple[object, ...] | None
    last_tick: int | None
    last_request: int | None
    floor: int | None
    status: Row
    forecast: PowerForecast | None

    def __init__(self, rating: int, *, placement: bool = False) -> None:
        self.placement = placement
        self.forecast = None
        self.rating = rating
        self.history = deque(maxlen=max(HOLDS) + 1)
        self.last_tick = self.context = None
        self.reset()
        self.status = {}

    def reset(self) -> None:
        self.history.clear()
        self.last_request = self.floor = None

    def _context(self, sample: Feedback, limit: int) -> tuple[object, ...]:
        context: tuple[object, ...] = (
            sample.position,
            sample.mode,
            sample.setpoint,
            limit,
        )
        if isinstance(sample.ve, VEBus):
            # A different DC budget invalidates evidence from before the change.
            context = (
                *context,
                sample.ve.charge_limit,
                sample.ve.discharge_limit,
                # The optional home study can keep the hold within a 50 W
                # band. Preview and limits still use exact live DC watts.
                (
                    ("band", int(sample.ve.mppt // 50))
                    if self.placement and sample.steady_load
                    else sample.ve.mppt
                ),
                sample.ve.priority,
            )
        if self.placement:
            context = (
                *context,
                sample.ve.active_input if isinstance(sample.ve, VEBus) else None,
            )
        return context

    def _room(
        self,
        sample: Feedback | None,
        limit: int,
        readback: int,
        power: float | None,
        waiting: bool,
    ) -> int:
        info = self.status
        room = 0
        if waiting or readback != limit:
            info["response"] = "unconfirmed"
        elif sample is not None and power is not None:
            if power > limit:
                info["response"] = "above-limit"
            elif power == sample.available and power < limit:
                info["response"] = "available"
            elif power < limit:
                info["response"] = "below-limit"
            else:
                info["response"] = "settled"
                spare = max(0, sample.available - limit)
                # Coincidence, not a claim that all discharge could be avoided.
                info["discharge_w"] = min(spare, max(0, -sample.battery))
                grid = grid_import(sample.mode, sample.grid)
                room = int(min(spare, grid - sample.setpoint, self.rating * 0.02))
        if self.placement and sample is not None and info["response"] == "settled":
            bound = placement_room(sample, room, self.rating)
            if bound is None:
                info.update(response="invalid-placement", discharge_w=0)
            room = bound or 0
            info["placement_room_w"] = room
        return room

    def filter(
        self,
        now: int,
        request: int | None,
        limit: int,
        readback: int,
        power: float | None,
        sample: Feedback | None,
        waiting: bool,
    ) -> int | None:
        """A reduction wins even if a previous AC response is still in flight."""
        info = self.status = dict(
            response="missing",
            discharge_w=0,
            hold_s=None,
            during_ramp=False,
            action="idle",
        )
        valid = (
            isinstance(sample, Feedback)
            and sample.valid(now, self.rating)
            and type(power) in (int, float)
            and power == sample.pv
        )
        current = sample if valid else None
        context = self._context(current, limit) if current is not None else None
        if self.last_tick != now - 1 or self.context != context:
            self.reset()
        self.context, self.last_tick = context, now
        room = self._room(current, limit, readback, power, waiting)
        info["during_ramp"] = request is not None and info["response"] in (
            "above-limit",
            "below-limit",
            "unconfirmed",
        )
        if request is not None and request <= limit:
            self.reset()
            info["action"] = "tighten" if request < limit else "equal"
            return request
        if (
            self.forecast is not None
            and info["response"] == "settled"
            and request is not None
            and request > limit
        ):
            target = request
            if (
                self.floor is not None
                and self.last_request is not None
                and now - self.last_request <= MAX_REQUEST_GAP
            ):
                target = min(target, self.floor)
            step = self.forecast.suggest(target, limit)
            if step is not None:
                self.reset()
                info.update(action="forecast" if step else "forecast-hold")
                return limit + step
        if room <= 0:
            self.reset()
            info["action"] = "no-margin" if info["response"] == "settled" else "wait"
            return None if request is None else limit
        assert current is not None and context is not None
        return self._hold(now, request, limit, room, current, context)

    def _hold(
        self,
        now: int,
        request: int | None,
        limit: int,
        room: int,
        sample: Feedback,
        context: tuple[object, ...],
    ) -> int | None:
        info = self.status
        if self.last_request is not None and now - self.last_request > MAX_REQUEST_GAP:
            self.reset()
        if request is not None:
            self.last_request = now
            self.floor = request if self.floor is None else min(self.floor, request)
        if self.floor is None:
            return None
        required = delay_for(info["discharge_w"])
        if self.placement:
            # On AC-Out the plant preview also tests the phase transfer
            # after the step. Recover sooner while PV can replace DC draw.
            if sample.position == 1 and info["discharge_w"] >= 200:
                required = 3 if info["discharge_w"] >= self.rating * 0.02 else 5
            elif sample.position == 2 and info["discharge_w"] >= self.rating * 0.02:
                required = 3
        self.history.append((required, room))
        info.update(hold_s=required, action="hold")
        if request is None:
            return None
        return self._release(request, limit, room, sample, context, now, self.floor)

    def _release(
        self,
        request: int,
        limit: int,
        room: int,
        sample: Feedback,
        context: tuple[object, ...],
        now: int,
        floor: int,
    ) -> int:
        info = self.status
        for seconds in HOLDS:
            if len(self.history) <= seconds:
                continue
            window = list(self.history)[-seconds - 1 :]
            if all(delay <= seconds for delay, _ in window):
                target = floor
                if self.placement and sample.position == 2 and seconds == 3:
                    # Dampen alternation between small and large upstream
                    # requests. Both requests must authorize a rise and the
                    # latest request is always a hard upper bound.
                    target = (floor + request) // 2
                allowed = min(target, limit + min(w for _, w in window))
                # An earlier observation or the ESS request can select a
                # smaller step. Check that exact step with the current targets.
                step = allowed - limit
                if (
                    self.placement
                    and sample.position == 1
                    and step < room
                    and placement_room(sample, step, self.rating) != step
                ):
                    self.reset()
                    info["action"] = "no-margin"
                    return limit
                info.update(hold_s=seconds, action="raise")
                self.reset()
                # A bounded step can leave part of this request outstanding.
                # Require fresh measurements for the new limit and another
                # ESS request before releasing any of that remainder.
                if allowed < request:
                    self.context = (*context[:3], allowed, *context[4:])
                    self.last_request = now
                    self.floor = request
                return allowed
        return limit
