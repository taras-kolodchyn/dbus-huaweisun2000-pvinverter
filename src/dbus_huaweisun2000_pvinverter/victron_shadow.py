"""Diagnostic-only AC source transitions. All ages use the same monotonic clock."""

from .power_limiter import PowerLimiter
from .power_shadow import MAX_AGE, MAX_SKEW
from .gx_schema import FIELDS
from .samples import (
    Fields,
    GridPair,
    GXSnapshot,
    PowerLimitDecision,
    WholeWatts,
    Watts,
    is_power,
    pv_output,
)
from .telemetry import Row
from .shadow_targets import (
    Blocked,
    Target,
    battery_snapshot,
    ess_mode,
    source_matches,
    source_target,
)

ROOT = "/Diagnostics/Shadow/Victron/"
Snapshot = tuple[float, Fields]
GX_MAX_AGE = 5
SOURCES = {1: "grid", 2: "generator", 240: "island"}
OUTPUTS = (
    "State",
    "Reason",
    "Watchdog",
    "MeterState",
    "Mode",
    "EssMode",
    "Position",
    "Mppt1/Power",
    "Mppt2/Power",
    "MpptPower",
    "ChargeBudget",
    "Backfeed",
    "Generation",
    "SampleAge",
    "Target",
    "Limit",
    "Reduction",
    "LimiterReason",
    "LastUpdateTimestamp",
    "GxTimestamp",
    "PairTimestamp",
)


def empty(state: str) -> Row:
    return {**dict.fromkeys((*FIELDS, *OUTPUTS)), "State": state}


class VictronShadow:
    """Keep the original zero-export comparison independent of GX availability."""

    def __init__(self) -> None:
        self._pv_time: float | None = None
        self._pair_time: float | None = None
        self._fault: str | None = "waiting"
        self._pair: GridPair | str = "waiting"
        self._generation: float = 0
        self._maximum = 0
        self._last_seen: float | None = None
        self._reset()

    def _reset(self) -> None:
        self._barrier = self._last_seen
        self._context: tuple[object, ...] | None = None
        self._matched: tuple[float, float] | None = None
        self._limiter: PowerLimiter | None = None
        self._decision: PowerLimitDecision | None = None

    def expire(self, pv_lost: bool) -> None:
        self._pair = "meter-timeout"
        self._pair_time = None
        if pv_lost:
            self._fault = "pv-timeout"
        if pv_lost or (self._context and self._context[0] == "grid"):
            self._reset()

    def observe(
        self, stamp: float, pv: Fields | None, problem: str | None, pair: Fields | None
    ) -> None:
        """Accept only prevalidated PV and the original matched meter pair."""
        if self._pv_time is not None and not 0 < stamp - self._pv_time <= MAX_AGE:
            self._reset()
            self._pair = "stale"
        self._fault = problem
        self._pv_time = stamp
        if problem:
            self._pair = problem
            self._reset()
            return
        assert pv is not None
        output = pv_output(pv)
        if output is None:
            self._fault = self._pair = "invalid-power"
            self._reset()
            return
        self._generation, rating = output
        if self._maximum != rating:
            self._pair = "waiting"
        self._maximum = rating
        if pair is not None:
            self._pair_time = stamp
            self._pair = GridPair.parse(pair)

    def _meter_clock(self, row: Row, now: float) -> float | None:
        if isinstance(self._pair, str):
            row["MeterState"] = self._pair
            return None
        row["MeterState"] = "active"
        row["PairTimestamp"] = self._pair.timestamp
        assert self._pair_time is not None
        stamp = self._pair_time + self._pair.offset
        if not all(0 <= now - t <= MAX_AGE for t in (stamp, self._pair_time)):
            row["MeterState"] = "meter-timeout"
        return stamp

    @staticmethod
    def _gx(row: Row, now: float, snapshot: Snapshot | None) -> float | None:
        gx_time = None
        if snapshot is not None and 0 <= now - snapshot[0] <= GX_MAX_AGE:
            gx_time, values = (
                snapshot
                if isinstance(snapshot, GXSnapshot)
                else GXSnapshot.capture(*snapshot)
            )
            row.update({k: values.get(k) for k in FIELDS})
        row["Mode"] = SOURCES.get(row["Source"], "unknown")
        row["EssMode"] = ess_mode(row)
        inputs = [row[f"L{i}/InputPower"] for i in (1, 2, 3)]
        if row["Mode"] == "generator" and all(map(is_power, inputs)):
            row["Backfeed"] = sum(max(0, -p) for p in inputs)
        return gx_time

    def _stop(self, row: Row, state: str, reason: str) -> Row:
        self._reset()
        row.update(State=state, Reason=reason)
        return row

    def _blocker(self, row: Row, now: float, gx_time: float | None) -> Blocked | None:
        if self._pv_time is None:
            row["Watchdog"] = "waiting"
            return Blocked("waiting", "no-pv-sample")
        if not 0 <= now - self._pv_time <= MAX_AGE:
            row["Watchdog"] = "timeout"
            return Blocked("inverter-lost", "pv-timeout")
        if self._fault:
            if self._fault == "idle":
                return Blocked("idle", "no-generation")
            row["Watchdog"] = "lost"
            return Blocked("inverter-lost", self._fault)
        row["Generation"] = self._generation
        row["SampleAge"] = int(now - self._pv_time)
        if gx_time is None:
            return Blocked("gx-unavailable", "missing-or-stale")
        if not source_matches(row):
            return Blocked("gx-unavailable", "unknown-source-or-topology")
        if row["Position"] != 1 and (
            row["Mode"] == "island" or row["Position"] != 2 * row["ActiveInput"]
        ):
            return Blocked("separate-input", "pv-not-on-active-bus")
        return None

    def evaluate(
        self, now: float, snapshot: Snapshot | None, position: int | None
    ) -> Row:
        row = empty("waiting")
        row.update(Position=position, Watchdog="healthy")
        meter_time = self._meter_clock(row, now)
        previous, self._last_seen = self._last_seen, self._pv_time
        gx_time = self._gx(row, now, snapshot)
        battery = battery_snapshot(row)
        row["ChargeBudget"] = battery.remaining() if battery is not None else None
        blocked = self._blocker(row, now, gx_time)
        if blocked:
            return self._stop(row, blocked.state, blocked.reason)
        # A generator must never inherit the grid limit, even without a meter.
        if row["Mode"] == "generator":
            self._stop(row, "generator", "avoid-backfeed")
            row.update(Target=0, Limit=0, Reduction=self._generation)
            return row
        outcome = source_target(row, self._pair, self._pair_time, now, battery)
        if isinstance(outcome, Blocked):
            return self._stop(row, outcome.state, outcome.reason)
        self._check_context(row, previous)
        assert gx_time is not None and self._pv_time is not None
        stamp = self._pv_time
        times: tuple[float, ...] = (stamp, gx_time)
        if row["Mode"] == "grid":
            assert self._pair_time is not None and meter_time is not None
            stamp = self._pair_time
            times = (stamp, gx_time, meter_time)
        return self._limit(row, outcome, stamp, gx_time, max(times) - min(times))

    def _check_context(self, row: Row, previous: float | None) -> None:
        context = (
            row["Mode"],
            row["ActiveInput"],
            row["Position"],
            row["EssMode"],
            row["Hub4Mode"],
            row["DynamicEssActive"],
            row["Mppt1/Instance"],
            row["Mppt2/Instance"],
            self._maximum,
        )
        if self._context is not None and self._context != context:
            self._reset()
            self._barrier = previous
        self._context = context

    def _match(
        self, row: Row, stamp: float, gx_time: float, skew: float, target: int
    ) -> bool:
        """A repeated PV sample can only tighten an existing decision."""
        if self._matched is not None and self._matched[0] == stamp:
            if self._decision is not None and target >= self._decision.target_w:
                row.update(self._decision.fields())
                return False
            if self._limiter is not None and skew > MAX_SKEW:
                self._decision = None
                row.update(State="waiting", Reason="waiting-for-pv")
                return False
            return True
        if skew > MAX_SKEW:
            if gx_time >= stamp:
                self._stop(row, "waiting", "unsynchronized")
            else:
                row.update(State="waiting", Reason="waiting-for-gx")
            return False
        if self._matched is None or stamp - self._matched[0] > MAX_AGE:
            self._limiter = self._decision = None
            self._matched = (stamp, gx_time)
        elif stamp > self._matched[0] and (
            self._limiter is not None or gx_time > self._matched[1]
        ):
            if self._limiter is None:
                self._limiter = PowerLimiter(self._maximum)
            self._matched = (stamp, gx_time)
        return True

    def _limit(
        self, row: Row, outcome: Target, stamp: float, gx_time: float, skew: float
    ) -> Row:
        # A new GX callback alone cannot qualify a pre-fault Huawei reading.
        if self._barrier is not None and stamp <= self._barrier:
            row.update(
                State="recovering", Watchdog="recovering", Reason="need-new-sample"
            )
            return row
        target = int(max(0, min(self._maximum, outcome.watts)))
        if not self._match(row, stamp, gx_time, skew, target):
            return row
        if self._limiter is None or self._matched is None or stamp != self._matched[0]:
            row.update(
                State="recovering", Watchdog="recovering", Reason="need-two-samples"
            )
            return row
        reason = outcome.reason
        decision = self._limiter.update(stamp, target)
        if row["Soc"] == 100:
            reason = "battery-full"
        elif row["ChargeBudget"] == 0:
            reason = "no-charge-headroom"
        self._decision = PowerLimitDecision(
            row["Mode"],
            reason,
            WholeWatts(target),
            WholeWatts(decision.limit_watts),
            decision.reason,
            Watts(max(0, row["Generation"] - decision.limit_watts)),
        )
        row.update(self._decision.fields())
        return row
