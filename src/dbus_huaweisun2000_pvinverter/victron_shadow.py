"""Diagnostic-only AC source transitions. All ages use the same monotonic clock."""

from .power_limiter import PowerLimiter
from .power_shadow import MAX_AGE, MAX_SKEW, _power
from .victron_reader import FIELDS

ROOT = "/Diagnostics/Shadow/Victron/"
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


def empty(state):
    return {**dict.fromkeys((*FIELDS, *OUTPUTS)), "State": state}


def _ess_mode(row):
    if row["Hub"] != 4 or row["EssAssistant"] != 5:
        return None
    if row["Hub4Mode"] == 3:
        return "external"
    if row["Hub4Mode"] not in (1, 2):
        return None
    state = row["BatteryLifeState"]
    if state == 9:
        return "keep-charged"
    if state in range(1, 9):
        return "optimized-batterylife"
    if state in range(10, 13):
        return "optimized"
    return None


def _charge_budget(row):
    """Gross ceiling for AC charging, after DC solar. Never subtract MPPT twice."""
    for i in (1, 2):
        prefix = f"Mppt{i}/"
        v, a = row[prefix + "Voltage"], row[prefix + "Current"]
        if (
            row[prefix + "Connected"] != 1
            or not _power(v)
            or v <= 0
            or not _power(a)
            or a < 0
            or type(row[prefix + "Instance"]) is not int
            or row[prefix + "Instance"] < 0
        ):
            return None
        row[prefix + "Power"] = v * a
    if row["Mppt1/Instance"] == row["Mppt2/Instance"]:
        return None
    solar = row["MpptPower"] = row["Mppt1/Power"] + row["Mppt2/Power"]
    soc, v = row["Soc"], row["Voltage"]
    ccl, ve = row["ChargeCurrentLimit"], row["VebusChargeCurrentLimit"]
    if (
        row["BmsControl"] != 1
        or row["BatteryConnected"] != 1
        or not _power(soc)
        or not 0 <= soc <= 100
        or not _power(v)
        or v <= 0
        or not _power(ccl)
        or ccl < 0
        or not _power(ve)
        or ve < 0
    ):
        return None
    if soc == 100:
        return 0
    return int(max(0, min(v * ccl - solar, v * ve)))


def _source_matches(row):
    """System and VE.Bus can briefly disagree during an input transfer."""
    if (
        row["Phases"] != 3
        or row["VebusConnected"] != 1
        or row["Position"] not in (0, 1, 2)
    ):
        return False
    active = row["ActiveInput"]
    if row["Mode"] == "island":
        return active == 240
    if row["Mode"] == "unknown" or active not in (0, 1):
        return False
    return row["Source"] == row["AcInput1" if active == 0 else "AcInput2"]


class VictronShadow:
    """Keep the original zero-export comparison independent of GX availability."""

    def __init__(self):
        self._pv_time = self._pair_time = None
        self._fault = "waiting"
        self._pair = {"State": "waiting"}
        self._generation = self._maximum = None
        self._last_seen = None
        self._reset()

    def _reset(self):
        self._barrier = self._last_seen
        self._context = self._matched = self._limiter = self._decision = None

    def observe(self, stamp, pv, problem, pair):
        """Accept only prevalidated PV and the original matched meter pair."""
        if self._pv_time is not None and not 0 < stamp - self._pv_time <= MAX_AGE:
            self._reset()
            self._pair = {"State": "stale"}
        self._fault = problem
        self._pv_time = stamp
        if problem:
            self._pair = {"State": problem}
            self._reset()
            return
        self._generation = pv["/Ac/Power"]
        if self._maximum != pv["/Ac/MaxPower"]:
            self._pair = {"State": "waiting"}
        self._maximum = int(pv["/Ac/MaxPower"])
        if pair is not None:
            self._pair_time = stamp
            self._pair = pair

    def evaluate(self, now, snapshot, position):
        row = empty("waiting")
        row["Position"] = position
        row["Watchdog"] = "healthy"
        row["MeterState"] = self._pair["State"]
        row["PairTimestamp"] = self._pair.get("MeterTimestamp")
        meter_time = self._pair_time
        if row["MeterState"] == "active":
            # Transfer only the wall-clock difference to the monotonic clock.
            if row["PairTimestamp"] is not None:
                meter_time += row["PairTimestamp"] - self._pair["PvStartTimestamp"]
            if not all(0 <= now - t <= MAX_AGE for t in (meter_time, self._pair_time)):
                row["MeterState"] = "meter-timeout"
        previous = self._last_seen
        self._last_seen = self._pv_time

        def stop(state, reason):
            self._reset()
            row.update(State=state, Reason=reason)
            return row

        if snapshot is not None and 0 <= now - snapshot[0] <= GX_MAX_AGE:
            gx_time, values = snapshot
            row.update({k: values.get(k) for k in FIELDS})
        else:
            gx_time = None
        source = row["Source"]
        mode = row["Mode"] = SOURCES.get(source, "unknown")
        row["EssMode"] = _ess_mode(row)
        inputs = [row[f"L{i}/InputPower"] for i in (1, 2, 3)]
        if mode == "generator" and all(map(_power, inputs)):
            row["Backfeed"] = sum(max(0, -p) for p in inputs)
        budget = row["ChargeBudget"] = _charge_budget(row)
        if self._pv_time is None:
            row["Watchdog"] = "waiting"
            return stop("waiting", "no-pv-sample")
        if not 0 <= now - self._pv_time <= MAX_AGE:
            row["Watchdog"] = "timeout"
            return stop("inverter-lost", "pv-timeout")
        if self._fault:
            if self._fault == "idle":
                return stop("idle", "no-generation")
            row["Watchdog"] = "lost"
            return stop("inverter-lost", self._fault)
        row["Generation"] = self._generation
        row["SampleAge"] = int(now - self._pv_time)
        if gx_time is None:
            return stop("gx-unavailable", "missing-or-stale")
        active = row["ActiveInput"]
        if not _source_matches(row):
            return stop("gx-unavailable", "unknown-source-or-topology")
        if position != 1 and (mode == "island" or position != 2 * active):
            return stop("separate-input", "pv-not-on-active-bus")
        # A generator must never inherit the grid limit, even without a meter.
        if mode == "generator":
            stop("generator", "avoid-backfeed")
            row.update(Target=0, Limit=0, Reduction=self._generation)
            return row

        stamp = self._pv_time
        output = [row[f"L{i}/OutputPower"] for i in (1, 2, 3)]
        if budget is None or not all(map(_power, output)):
            return stop("gx-unavailable", "invalid-bms-mppt-or-phases")
        if mode == "island":
            # For AC-Out PV, signed Quattro output equals load minus Huawei.
            target = self._generation + sum(output) + budget
            reason = "island-balance"
        else:
            if row["MeterState"] != "active":
                return stop("meter-lost", row["MeterState"])
            stamp = self._pair_time
            row["Generation"] = self._pair["Generation"]
            row["SampleAge"] = int(now - stamp)
            if not row["EssMode"] or row["EssMode"] == "external":
                return stop("ess-unavailable", "unsupported-ess-mode")
            if row["DynamicEssError"] not in (None, 0) or (
                row["DynamicEssActive"] and row["DynamicEssError"] is None
            ):
                return stop("ess-unavailable", "dynamic-ess-error")
            if not _power(row["GridSetpoint"]) or not _power(row["BatteryPower"]):
                return stop("gx-unavailable", "invalid-grid-or-battery-power")
            flow = self._pair["GridPower"]
            reason = "total"
            if row["Hub4Mode"] == 2:
                flow = 3 * min(self._pair[f"L{i}/GridPower"] for i in (1, 2, 3))
                reason = "per-phase"
            # Battery power already includes MPPT. Do not count hypothetical
            # additional charging as a load or assume ESS will request it.
            allowed = min(
                row["Voltage"] * row["ChargeCurrentLimit"], row["MpptPower"] + budget
            )
            if row["Soc"] == 100:
                allowed = 0
            excess = max(0, row["BatteryPower"] - allowed)
            target = (
                self._pair["Generation"] + flow - max(0, row["GridSetpoint"]) - excess
            )

        context = (
            mode,
            active,
            position,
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
        # A new GX callback alone cannot qualify an old Huawei reading after
        # a fault or source change. Meter pairs arrive less often than GX polls.
        if self._barrier is not None and stamp <= self._barrier:
            row.update(
                State="recovering", Watchdog="recovering", Reason="need-new-sample"
            )
            return row
        target = int(max(0, min(self._maximum, target)))
        times = (stamp, gx_time, meter_time) if mode == "grid" else (stamp, gx_time)
        skew = max(times) - min(times)
        if self._matched is not None and self._matched[0] == stamp:
            # New GX data can tighten a synchronized estimate. Never start or
            # advance a rise hold from repeated use of the same Huawei data.
            if self._decision is not None and target >= self._decision["Target"]:
                row.update(self._decision)
                return row
            if self._limiter is not None and skew > MAX_SKEW:
                self._decision = None
                row.update(State="waiting", Reason="waiting-for-pv")
                return row
        else:
            if skew > MAX_SKEW:
                if gx_time > stamp:
                    return stop("waiting", "unsynchronized")
                row.update(State="waiting", Reason="waiting-for-gx")
                return row
            if self._matched is None or stamp - self._matched[0] > MAX_AGE:
                self._limiter = self._decision = None
                self._matched = (stamp, gx_time)
            elif stamp > self._matched[0] and (
                self._limiter is not None or gx_time > self._matched[1]
            ):
                if self._limiter is None:
                    self._limiter = PowerLimiter(self._maximum)
                self._matched = (stamp, gx_time)
        if self._limiter is None or stamp != self._matched[0]:
            row.update(
                State="recovering", Watchdog="recovering", Reason="need-two-samples"
            )
            return row
        decision = self._limiter.update(stamp, target)
        if row["Soc"] == 100:
            reason = "battery-full"
        elif budget == 0:
            reason = "no-charge-headroom"
        self._decision = dict(
            State=mode,
            Reason=reason,
            Target=target,
            Limit=decision.limit_watts,
            LimiterReason=decision.reason,
            Reduction=max(0, row["Generation"] - decision.limit_watts),
        )
        row.update(self._decision)
        return row
