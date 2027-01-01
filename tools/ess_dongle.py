"""Offline ESS experiment. A single serialized channel on a virtual ms clock."""

from collections import Counter, deque
import heapq
import io

from simulate_dongle_latency import (
    CONFIRM,
    LAB_SERIAL,
    RATING,
    RECONNECT,
    WRITE,
    Device,
    Exchange,
    latency,
)
from simulate_smart_dongle import _receive
from ess_watchdog import ESS_TIMEOUT
from ess_reconciliation import Intent, Reconciliation
from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter

POLICIES = ("fixed-1s", "fixed-5s", "adaptive")
INTERRUPT = (
    "lost-ack",
    "old-limit",
    "foreign",
    "changed",
    "replacement",
    "percent",
    "stalled",
    "cloud-at-limit",
    "rating-changed",
    "gradient-changed",
)
CASES = ("fixed", "jitter", "slow-read", "slow-confirm", "late-write", *INTERRUPT)
AUDIT_MS = 15000
GROUP_MS = 6000
SMALL_CUT_W = RATING // 200
PAIR = ("limit", "pv")
READ_TIMEOUT = 5000
RECONCILE_MS = 100000
FAST_WINDOW = 6000
MAX_SAMPLE_AGE = 6000


class TimedDongle:
    """Schedule reads, cuts and mandatory verification without blocking D-Bus.

    Control decisions consume decoded replies and explicit site observations.
    A session begins with an inventory and an unrestricted synthetic inverter.
    """

    def __init__(
        self,
        policy="adaptive",
        case="fixed",
        seed=0,
        gradient=5,
        loopback=False,
        trace=False,
        *,
        ramp_mode="restart",
        group_ms=GROUP_MS,
    ):
        if (
            policy not in POLICIES
            or case not in CASES
            or type(seed) is not int
            or seed < 0
            or type(loopback) is not bool
            or type(group_ms) is not int
            or not 0 <= group_ms <= GROUP_MS
        ):
            raise ValueError("Invalid offline timing experiment")
        self.policy, self.case, self.seed = policy, case, seed
        self.device = Device(gradient, 2, loopback, ramp_mode=ramp_mode)
        self.config = dict(
            identity=LAB_SERIAL,
            rating=RATING,
            gradient=int(gradient * 1000),
            percent=1000,
            scheduling=1,
            timer=90,
        )
        self.ramp_mode = ramp_mode
        self.group_ms = group_ms
        self.group_until = self.grouped = 0
        self.audit = deque(self.config)
        self.audit_slot = AUDIT_MS // len(self.config)
        self.periodic = deque(self.config)
        self.next_audit = 0
        self.drift = self.evidence = None
        self.limiter = PowerLimiter(RATING)
        self.now = self.epoch = self.tx = self.seq = 0
        self.events = []
        self.reads = deque()
        self.preflight = deque()
        self.counts = Counter()
        self.busy = self.late = self.confirmed = self.timeouts = 0
        self.commands = []
        self.trace = [] if trace else None
        self.active = self.pending = self.check = self.recovery = None
        self.stop_reason = None
        self.expected = RATING
        self.online = True
        self.sleeping = False
        self.next_poll = self.fast_until = self.slow_until = 0
        self.pair_limit = self.power = self.sample_at = None
        self.verify_at = self.target = self.last_request = None
        self.device.connect()

    def close(self):
        self.device.channel.close()

    @property
    def physical_w(self):
        """Only for the independent meter, plant balance and scoring."""
        return self.device.registers.plant.power

    def site_sample(self, stamp, ac_w, solar_floor_w):
        """Supply independent lab measurements even when the dongle is down."""
        if self.evidence and not self.stop_reason:
            if type(stamp) is not int or stamp != self.now:
                self.evidence.invalid = "stale-site"
            else:
                self.evidence.site(stamp, ac_w, solar_floor_w)

    @property
    def observed(self):
        if (
            self.stop_reason
            or self.check
            or not self.online
            or self.sample_at is None
            or self.now - self.sample_at > MAX_SAMPLE_AGE
        ):
            return None
        return self.expected

    @property
    def state(self):
        if self.stop_reason:
            return self.stop_reason
        if self.check:
            return "ambiguous-response" if self.check.issue else "reconciling"
        if not self.online:
            return "disconnected"
        if self.observed is None:
            return "waiting"
        if self.pending:
            return "confirming"
        return "cuts-only" if self.recovery == "matched" else "tracking"

    @property
    def interval(self):
        if self.check:
            return 1000
        if self.policy != "adaptive":
            return 1000 if self.policy == "fixed-1s" else 5000
        if self.sleeping and self.expected == RATING:
            return 30000
        if self.now < self.slow_until:
            return (
                2000 if self.expected < RATING or self.now < self.fast_until else 5000
            )
        if self.now < self.fast_until:
            return 500
        if self.expected < RATING or self.pending:
            return 1000
        return 5000

    def night(self, active):
        if type(active) is not bool:
            raise ValueError("Expected explicit day/night signal")
        self.sleeping = active
        self.target = None
        self.next_poll = self.now

    def load_drop(self):
        self.fast_until = self.now + FAST_WINDOW
        if self.policy == "adaptive":
            self.next_poll = self.now

    def accepts(self, watts):
        if (
            self.observed is None
            or self.sleeping
            or type(watts) not in (int, float)
            or not 0 <= watts <= RATING
        ):
            return False
        bound = self.pending.target if self.pending else self.expected
        if self.recovery == "matched" and watts >= bound:
            return False
        return True

    def request(self, watts):
        if not self.accepts(watts):
            return False
        bound = self.pending.target if self.pending else self.expected
        # Never replace a queued cut with a rebound. A later request is
        # necessary to lift a limit, even after the normal rise hold.
        decision = self.limiter.update(self.now / 1000, watts)
        self.last_request = self.now
        target = decision.limit_watts
        if self.target is not None:
            target = min(self.target, target)
        self.target = None if target == bound else target
        if self._grouping(bound) and decision.changed:
            self.grouped += 1
            self._log("group", watts=target, until=self.group_until)
        return True

    def _grouping(self, bound):
        # A burst shares one deadline, anchored to the preceding dispatch.
        # Never extend it on a heartbeat or across a reconnect.
        return (
            self.target is not None
            and self.target > 0
            and 0 < bound - self.target <= SMALL_CUT_W
            and self.fast_until <= self.now < self.group_until
            and self.recovery is None
        )

    def _log(self, event, **fields):
        if self.trace is not None:
            self.trace.append(dict(ms=self.now, event=event, **fields))

    def stop(self, reason):
        if self.check and not self.stop_reason:
            self.recovery = reason
        self.stop_reason = self.stop_reason or reason
        self.target = None
        self._log("stop", reason=self.stop_reason)

    def _at(self, when, callback, *args):
        self.seq += 1
        heapq.heappush(self.events, (when, self.seq, callback, args))

    def _next(self):
        if not self.online or self.stop_reason or self.active:
            return
        if self.pending:
            if self.verify_at is not None and self.now >= self.verify_at:
                self.verify_at = None
                self._send("verify")
            return
        if self.preflight:
            self._send(self.preflight.popleft())
            return
        if self.audit:
            self._send(self.audit.popleft())
            return
        # Stagger routine reads so they don't occupy six consecutive slots.
        # A queued cut takes precedence unless an entire audit slot was missed.
        if self.now >= self.next_audit + self.audit_slot:
            self._audit_one()
            return
        if (
            self.target is not None
            and self.observed is not None
            and not self._grouping(self.expected)
        ):
            if self.recovery == "matched":
                self.preflight.extend((*self.config, "recheck"))
                self._send(self.preflight.popleft())
            else:
                self._dispatch()
            return
        if not self.reads and self.now >= self.next_poll:
            self.reads.extend(PAIR)
            self.next_poll = self.now + self.interval
        if self.reads:
            self._send(self.reads.popleft())
        elif self.now >= self.next_audit:
            self._audit_one()

    def _audit_one(self):
        self._send(self.periodic[0])
        self.periodic.rotate(-1)
        self.next_audit = self.now + self.audit_slot

    def _dispatch(self):
        watts, self.target = self.target, None
        if watts is None or self.observed is None or watts == self.expected:
            return
        if self.recovery == "matched" and watts >= self.expected:
            return
        self.pending = Intent(self.now, self.expected, watts, self.power)
        self.evidence = Reconciliation(
            self.pending, RATING, RATING * self.config["gradient"] / 100000
        )
        self.group_until = self.now + self.group_ms if watts < self.expected else 0
        self.commands.append((self.now, watts))
        self._at(self.now + CONFIRM, self._deadline, self.pending)
        self._send("urgent" if watts < self.expected else "normal", watts)

    def _send(self, kind, watts=None):
        index = self.counts[kind]
        self.counts[kind] += 1
        delay = latency(self.case, self.seed, kind, index)
        if self.case == "late-write" and kind == "urgent" and not index:
            # Accepted just before the 3 s deadline. Response arrives in a new session.
            delay = 5600
        self.tx = (self.tx + 1) & 0xFFFF
        op = self.active = Exchange(kind, self.epoch, self.tx, self.now, delay, watts)
        self._log("send", kind=kind, epoch=op.epoch, tx=op.tx, watts=watts)
        self._at(self.now + delay // 2, self._deliver, op)
        self._at(self.now + READ_TIMEOUT, self._timeout, op)

    def _deliver(self, op):
        if self.active != op:
            return
        interrupt = (
            op.kind in WRITE and self.case in INTERRUPT and len(self.commands) == 1
        )
        if interrupt and self.case == "old-limit":
            self._disconnect()
            return
        reply = self.device.exchange(op)
        if interrupt:
            self._disconnect()
            if self.case == "foreign":
                self.device.registers.inject("external-limit", 4321)
            elif self.case == "replacement":
                self.device.registers.inject("replace-device", 42)
            elif self.case == "percent":
                self.device.registers.values[40125] = 800
            elif self.case == "rating-changed":
                self.device.registers.values[30075] = 20000
            elif self.case == "gradient-changed":
                self.device.registers.values[42017] = (
                    500 if self.config["gradient"] == 5000 else 5000
                )
            elif self.case in ("stalled", "cloud-at-limit"):
                self.device.registers.plant.ramp_start = (
                    self.now + RECONCILE_MS
                ) / 1000 + 10
                if self.case == "cloud-at-limit":
                    self.device.registers.inject("sun", max(0, op.watts - 5))
            return
        self._at(op.sent + op.rtt, self._reply, op, reply)

    def _timeout(self, op):
        if op == self.active and not self.stop_reason:
            self.timeouts += 1
            self._disconnect()

    def _deadline(self, pending):
        if self.pending is pending and not self.stop_reason:
            self.timeouts += 1
            self._disconnect()

    def _disconnect(self):
        self._log("disconnect")
        self.preflight.clear()
        self.audit.clear()
        self.group_until = 0
        self.slow_until = self.now + 10000
        self.limiter = PowerLimiter(RATING, fallback_watts=self.expected)
        if self.pending:
            self.check = self.evidence
        elif self.check:
            self.check.last_good = None
            self.check.revalidating = False
        self.active = self.pending = self.verify_at = self.target = None
        self.sample_at = self.power = self.pair_limit = None
        self.device.channel.close()
        self.online = False
        self.epoch += 1
        self.tx = 0
        self._at(self.now + RECONNECT, self._connect)

    def _connect(self):
        if self.stop_reason:
            return
        self.device.connect()
        self.online = True
        self.reads.clear()
        self.audit = deque(self.config)
        self.periodic = deque(self.config)
        self.next_poll = self.now

    def _reply(self, op, frame):
        if self.active != op or self.epoch != op.epoch:
            self.late += 1
            return
        self.active = None
        if self.stop_reason:
            return
        tx, pdu = _receive(io.BytesIO(frame))
        if tx != op.tx:
            self.stop("invalid-transaction")
            return
        value = op.decode(pdu)
        if self.policy == "adaptive" and self.now - op.sent > 500:
            self.slow_until = self.now + 10000
            if op.kind == "pv" and not self.check:
                # Give a congested connection breathing room. Never defer
                # register verification, a new command or reconciliation.
                self.next_poll = max(self.next_poll, self.now + 1000)
        self._log("reply", kind=op.kind, value=value)
        if op.kind in WRITE:
            self.verify_at = self.now + 1000
        elif op.kind in self.config:
            if value != self.config[op.kind]:
                self.drift = op.kind
                self.stop(
                    "identity-mismatch" if op.kind == "identity" else "config-changed"
                )
            elif op.kind == "timer" and not self.preflight:
                self.next_audit = self.now + self.audit_slot
        elif op.kind == "recheck":
            if value != self.expected:
                self.stop("foreign-limit")
            else:
                self._dispatch()
        elif op.kind == "verify":
            if value != self.pending.target:
                self.stop("foreign-limit")
                return
            self.confirmed += 1
            self.expected = value
            self.pending = self.evidence = None
            self.reads.clear()
            self.next_poll = self.now
        elif op.kind == "limit":
            if not self.check and value != self.expected:
                self.stop("foreign-limit")
                return
            self.pair_limit = value
        elif op.kind == "pv":
            self._sample(op.sent, value)

    def _sample(self, stamp, power):
        if not 0 <= power <= RATING:
            self.stop("invalid-pv")
            return
        self.sample_at, self.power = stamp, power
        if self.check:
            if self.now >= self.check.intent.sent + RECONCILE_MS:
                self.stop("ac-unverified")
                return
            result = self.check.observe(self.now, self.pair_limit, power)
            if self.case == "changed" and result is None:
                self.device.registers.inject("external-limit", 4321)
            if result is None:
                self.check.revalidating = False
                return
            if result == "matched" and not self.check.revalidating:
                # A slow ramp can outlive the inventory read on reconnect.
                # Keep the limit unavailable through a fresh inventory and
                # one last corroborated limit/power pair.
                self.check.revalidating = True
                self.preflight.extend((*self.config, *PAIR))
                return
            self.recovery = result
            if result != "matched":
                self.stop(result)
                return
            self.expected = self.pair_limit
            self.check = self.last_request = self.evidence = None
            self.limiter = PowerLimiter(RATING, ceiling_watts=self.expected)
            self._log("reconciled", watts=self.expected)

    def _expiry(self):
        if self.check:
            return self.check.intent.sent + RECONCILE_MS, "ac-unverified"
        if self.last_request is not None:
            return self.last_request + ESS_TIMEOUT * 1000, "ess-timeout"
        return None, None

    def advance(self, until, *, defer_dispatch=False):
        """Optionally process external inputs before a simultaneous poll."""
        if type(until) is not int or until < self.now:
            raise ValueError("Expected monotonic integer milliseconds")
        while True:
            while self.events and self.events[0][0] <= self.now:
                _, _, callback, args = heapq.heappop(self.events)
                callback(*args)
            expiry, reason = self._expiry()
            if not self.stop_reason:
                if expiry is not None and self.now >= expiry:
                    self.stop(reason)
                if not defer_dispatch or self.now != until:
                    self._next()
            if self.now == until:
                break
            due = [until]
            if self.events:
                due.append(self.events[0][0])
            if not self.stop_reason and expiry is not None:
                due.append(expiry)
            if self.online and not self.active and not self.stop_reason:
                if self.pending:
                    due.append(self.verify_at)
                else:
                    due.extend((self.next_poll, self.next_audit))
                    if self._grouping(self.expected):
                        due.append(self.group_until)
            end = min(due)
            if self.active:
                self.busy += end - self.now
            self.device.move(end)
            self.now = end

    def summary(self):
        limits = [RATING] + [w for _, w in self.commands]
        changes = [b - a for a, b in zip(limits, limits[1:]) if a != b]
        return dict(
            state=self.state,
            recovery=self.recovery,
            evidence_issue=self.check.issue if self.check else None,
            config_drift=self.drift,
            ramp_mode=self.ramp_mode,
            group_ms=self.group_ms,
            grouped=self.grouped,
            reversals=sum(a * b < 0 for a, b in zip(changes, changes[1:])),
            sent=dict(self.counts),
            busy_ms=self.busy,
            writes=len(self.commands),
            confirmed=self.confirmed,
            reconnects=self.epoch,
            timeouts=self.timeouts,
            late_replies=self.late,
            commands=self.commands,
        )
