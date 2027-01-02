"""Bound early cuts and battery-aware recovery from repeating demand."""

from collections import deque
from dataclasses import dataclass

from budget_plant import DISCHARGE_LIMIT, GRID_TARGET
from write_budget import (
    MIN_RECOVERY_W,
    RATING,
    RENEWAL_MS,
    SAMPLE_MS,
    BatterySample,
    WriteBudget,
)

SAMPLE_S = SAMPLE_MS // 1000
RISE_HOLD_S = 30
STEP_W = 300
MAX_EARLY_CUT_W = RATING // 10
SMALL_RISE_W = 2000
EXTRA_HOLD_MS = 2 * SAMPLE_MS


def floor_step(watts: int) -> int:
    return watts // STEP_W * STEP_W


def can_group(first: int, middle: int, low: int, rate: int) -> bool:
    """Bound the extra reduction using the actual coarse dispatch levels."""
    step = floor_step(middle) - floor_step(low)
    return (
        low >= STEP_W
        and 0 < step <= min(MAX_EARLY_CUT_W, rate * SAMPLE_S)
        and step <= floor_step(first) - floor_step(middle)
    )


def paired_limits(levels: list[int], rate: int, peak: int) -> tuple[int, int] | None:
    """Move rounding slack between two cuts on a previously observed descent."""
    if len(levels) != 5 or levels[-1] != 0:
        return None
    top, first, middle, low, _ = levels
    start, upper, lower = floor_step(top), floor_step(first), floor_step(low)
    # Keep another grid-target margin below the anticipated low request.
    offset = low - lower - GRID_TARGET
    high, bottom = upper - offset, lower + offset
    if (
        offset <= 0
        or not can_group(first, middle, low, rate)
        or high < middle
        or start <= upper
        or max(start - high, upper - lower, bottom) > rate * SAMPLE_S
    ):
        return None

    # Both trajectories settle before the next decision. Spend only
    # export already avoided within this descent, including the zero tail.
    old = new = start
    relief = avoided = 0
    for request, before, after in zip(
        levels[1:],
        (upper, lower, lower, 0),
        (high, bottom, bottom, 0),
        strict=True,
    ):
        demand = request + GRID_TARGET if request else 0
        for _ in range(SAMPLE_S):
            old = max(old - rate, before)
            new = max(new - rate, after)
            avoided += max(0, old - demand) - max(0, new - demand)
            if avoided < 0 or new - demand > peak:
                return None
            relief += min(DISCHARGE_LIMIT, max(0, request - old))
            relief -= min(DISCHARGE_LIMIT, max(0, request - new))
    return (high, bottom) if relief > 0 else None


@dataclass(frozen=True)
class Plateau:
    """One possible rise and the time of an already expected nonzero cut."""

    request: int
    limit: int
    cut: int
    cut_ms: int


def plan_plateau(cycle: list[int], now_ms: int, rate: int, peak: int) -> Plateau | None:
    """Check a learned cycle against paired cuts before proposing a finer rise."""
    if not cycle or not cycle[0] or cycle[-1] or len(cycle) * SAMPLE_MS > RENEWAL_MS:
        return None
    top = cycle[0]
    drop = next(i for i, value in enumerate(cycle) if value != top)
    levels = [top, *cycle[drop : cycle.index(0)], 0]
    if any(a <= b for a, b in zip(levels, levels[1:])):
        return None
    pair = paired_limits(levels, rate, peak)
    if pair is None:
        return None
    first, low = pair
    full, raised = floor_step(top), top - GRID_TARGET
    bottom = floor_step(levels[3])
    seconds = drop * SAMPLE_S - RISE_HOLD_S
    # Lead by just one response tick. Bound both the observed load step
    # and the corresponding AC change before the next measurement.
    if (
        not full < raised <= DISCHARGE_LIMIT
        or max(top - levels[1], rate) > MAX_EARLY_CUT_W
        or (seconds - 1) * rate < raised
        or low <= rate
    ):
        return None

    # The plateau must pay for the earlier cut and the lower final cap.
    # Compare every second, including the transition to zero demand.
    old = new = relief = 0
    for duration, request, before, after in (
        (seconds - 1, top, full, raised),
        (1, top, full, first),
        (SAMPLE_S, levels[1], first, first),
        (SAMPLE_S, levels[2], low, bottom),
        (SAMPLE_S, levels[3], low, bottom),
        (SAMPLE_S, 0, 0, 0),
    ):
        demand = request + GRID_TARGET if request else 0
        for _ in range(duration):
            old = max(old - rate, min(old + rate, before))
            new = max(new - rate, min(new + rate, after))
            relief += max(0, request - old) - max(0, request - new)
            if relief < 0 or new > max(old, demand):
                return None
    if not relief:
        return None
    return Plateau(top, raised, first, now_ms + drop * SAMPLE_MS - 1000)


class FallingRequests:
    """Learn a short descending sequence from past requests only."""

    def __init__(self) -> None:
        self._history: deque[list[int]] = deque(maxlen=2)
        self._steps: list[int] = []
        self._last: int | None = None
        self._pair: tuple[int, int] | None = None
        self.paired_cuts = 0

    def refine(
        self,
        sample: BatterySample,
        proposed: int,
        rate: int,
        peak: int,
        conserve: bool,
        *,
        protect_zero: bool = False,
    ) -> int:
        """Refine two existing reductions. All rises retain the coarse grid."""
        pair, self._pair = self._pair, None
        ordinary = floor_step(proposed)
        if ordinary <= sample.limit <= proposed:
            # Keep an already dispatched fine cap inside its original bin.
            return sample.limit
        if (
            not conserve
            or len(self._history) != 2
            or self._history[0] != self._history[1]
            or sample.output != sample.limit
            or sample.available < sample.request
        ):
            return ordinary
        levels = self._history[-1]
        if self._steps != levels[: len(self._steps)]:
            return ordinary
        if (
            len(self._steps) == 2
            and proposed == sample.request
            and sample.limit == floor_step(levels[0])
        ):
            self._pair = paired_limits(levels, rate, peak)
            if self._pair is not None:
                return self._pair[0]
        # The normal grouping rule must independently authorize the
        # second cut on a fresh sample at the expected first limit.
        if (
            pair is not None
            and len(self._steps) == 3
            and sample.limit == pair[0]
            and proposed == levels[3]
        ):
            self.paired_cuts += 1
            if protect_zero:
                # Do not let a finer last cap raise the first second of
                # export when the next actual request is zero.
                return min(pair[1], max(ordinary, rate))
            return pair[1]
        return ordinary

    def filter(
        self, tick: int, request: int, output: int, rate: int, *, conserve: bool = False
    ) -> int:
        if self._last is None or tick != self._last + SAMPLE_S:
            self._history.clear()
            self._steps = []
            self._pair = None
        self._last = tick
        if self._steps and request >= self._steps[-1]:
            if len(self._steps) > 1:
                self._history.append(self._steps)
            self._steps = []
        # Keep the initial level and at most four reductions. Require two
        # matching cuts in the current sequence before anticipating a third.
        if len(self._steps) < 5:
            self._steps.append(request)
        if len(self._steps) != 3 or len(self._history) != 2:
            return request
        first, last = self._history
        if first != last or last[:3] != self._steps:
            return request
        # The modeled AC trajectory must stay above the present request
        # through the expected next cut(s). Never advance a rise.
        for ahead in range(len(last) - 3, 0, -1):
            if output - ahead * SAMPLE_S * rate >= request:
                return last[2 + ahead]
        # Under pressure trade at most one interval of the next observed
        # step for one fewer command. Never predict a fast drop to zero.
        if (
            conserve
            and len(last) > 3
            and output >= request
            and can_group(last[1], request, last[3], rate)
        ):
            return last[3]
        return request


class CycleRecovery:
    """Share scarce attempts across repeated loads that return to zero."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._last: int | None = None
        self._zero = False
        self._cycle: list[int] = []
        self._history: deque[list[int]] = deque(maxlen=2)
        self._plan: int | None = None
        self._plateau: Plateau | None = None

    def plateau_limit(
        self, sample: BatterySample, conserve: bool, peak: int, budget: WriteBudget
    ) -> int | None:
        """Pass the whole proposed rise through the existing 30-second hold."""
        if len(self._cycle) == 1:
            self._plateau = None
            if (
                conserve
                and sample.limit == sample.output == 0
                and len(self._history) == 2
                and self._history[0] == self._history[1]
                and sample.request == self._history[0][0]
            ):
                self._plateau = plan_plateau(
                    self._history[0], sample.ms, self._rate, peak
                )
                if self._plateau and not budget.can_lead_cut(self._plateau.cut_ms):
                    self._plateau = None
        plan = self._plateau
        if plan is None:
            return None
        if (
            sample.ms >= plan.cut_ms
            or sample.request != plan.request
            or self._plan is not None
            or (
                len(self._cycle) > 1 + RISE_HOLD_S // SAMPLE_S
                and sample.limit != plan.limit
            )
        ):
            self._plateau = None
            return None
        return plan.limit

    def lead_cut(self, ms: int, cap: int, output: int, available: int) -> int | None:
        """Tighten a confirmed plateau once, without fabricating a heartbeat."""
        plan = self._plateau
        if plan is None or ms != plan.cut_ms:
            return None
        self._plateau = None
        if (
            self._last != ms + 1000 - SAMPLE_MS
            or cap != plan.limit
            or output != cap
            or available < plan.request
        ):
            return None
        return plan.cut

    def _plateau_energy(self, limit: int, seconds: int) -> int:
        """Delivered watt-seconds from rest, including the one-second ramp."""
        ramp = min(seconds, (limit - 1) // self._rate)
        return self._rate * ramp * (ramp + 1) // 2 + limit * (seconds - ramp)

    def _choose(self, budget: WriteBudget) -> int | None:
        if (
            len(self._history) != 2
            or self._history[0] != self._history[1]
            or self._cycle != self._history[0][: len(self._cycle)]
        ):
            return None
        cycle = self._history[0]
        # A high plateau, one sample per descending level, then zero.
        drop = next(i for i, value in enumerate(cycle) if value != cycle[0])
        levels = [cycle[0], *cycle[drop : cycle.index(0)], 0]
        steps = [floor_step(w) for w in levels]
        if not 4 <= len(steps) <= 5 or any(
            not 0 < a - b <= self._rate * SAMPLE_S for a, b in zip(steps, steps[1:])
        ):
            return None
        if not budget.cycle_pressure(len(cycle) * SAMPLE_MS, len(steps)):
            return None
        full, first = steps[:2]
        if full - first > MAX_EARLY_CUT_W:
            return None
        seconds = drop * SAMPLE_S - RISE_HOLD_S
        if seconds * self._rate < full or levels[0] > DISCHARGE_LIMIT:
            return None

        # Count the rise, first drop, remaining positive cuts and zero.
        # Budget for one grouped pair if there are two remaining cuts.
        # Both ramps settle by the second drop. Credit the full rise with
        # the whole first interval to avoid overstating partial relief.
        writes = min(len(steps), 4)
        partial_ws = self._plateau_energy(first, seconds) + first * SAMPLE_S
        full_ws = self._plateau_energy(full, seconds) + levels[1] * SAMPLE_S
        return first if partial_ws * writes > full_ws * (writes - 1) else None

    def observe(self, sample: BatterySample, budget: WriteBudget) -> int | None:
        """Return a ceiling only while the live request matches the learned prefix."""
        request = sample.request
        rising = self._zero and request > 0
        if (
            self._last != sample.ms - SAMPLE_MS
            or sample.available < request
            or (not rising and len(self._cycle) * SAMPLE_MS >= RENEWAL_MS)
        ):
            self._history.clear()
            self._cycle = []
            self._plan = None
            self._plateau = None
            rising = False
        self._last = sample.ms
        self._zero = request == 0
        if rising:
            if self._cycle:
                self._history.append(self._cycle)
            self._cycle = []
            self._plan = None
        elif not self._cycle:
            return None
        i = len(self._cycle)
        self._cycle.append(request)
        # Keep the original request throughout the hold. An abandoned
        # forecast must never survive in the limiter's pending minimum.
        if i * SAMPLE_S == RISE_HOLD_S and not sample.limit and not sample.output:
            self._plan = self._choose(budget)
        if self._plan is not None and (
            i >= len(self._history[0]) or request != self._history[0][i] or not request
        ):
            self._plan = None
        return self._plan


class ReservePriority:
    """Let persistent small loads compete for reserve after a short extra hold."""

    def __init__(self, rate: int) -> None:
        self._rate = rate
        self._start = 0
        self._last: int | None = None
        self._pair: tuple[int, int] | None = None
        self.held = 0

    def filter(self, sample: BatterySample, wish: int, using_reserve: bool) -> int:
        cap, now = sample.limit, sample.ms
        if (
            not using_reserve
            or not MIN_RECOVERY_W <= wish - cap < SMALL_RISE_W
            # A longer pulse can reach a higher peak. Only reallocate a
            # step the plant can reverse in one second if demand falls.
            or wish - cap > self._rate
            or not sample.supports(wish)
        ):
            self._pair = None
            return wish
        if self._last != now - SAMPLE_MS or self._pair != (cap, wish):
            self._start = now
        self._pair = (cap, wish)
        self._last = now
        if now - self._start < EXTRA_HOLD_MS:
            self.held += 1
            return cap
        return wish
