"""Virtual millisecond clock for a single synthetic SUN2000 connection."""

from __future__ import annotations

import argparse
import heapq
import io
import json
import math
import random
import struct
import sys
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any
    from simulation_types import Events, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulate_smart_dongle import (  # noqa: E402
    LAB_SERIAL as LAB_SERIAL,
    RATING as RATING,
    READ_BLOCKS,
    WORDS,
    _Registers,
    _frame,
    _paired,
    _receive,
)
from ess_source_recovery import SourceRecovery  # noqa: E402

CASES = (
    "fixed",
    "jitter",
    "slow-read",
    "late-read",
    "late-write",
    "link-loss",
    "foreign",
    "replacement",
    "inflight",
    "drop-write",
    "slow-confirm",
)
TRIP = 250
WINDOW = 10000
END = 120000
RECONNECT = 2000
CONFIRM = SourceRecovery.CONFIRM_S * 1000
READ = {
    "pv": 32080,
    "rating": 30075,
    "gradient": 42017,
    "limit": 40126,
    "identity": 30015,
    "recheck": 40126,
    "verify": 40126,
    "percent": 40125,
    "scheduling": 42014,
    "timer": 42019,
}
WRITE = {"urgent": 0, "normal": 9000}
BLOCK_READ = {
    "limits": (40125, 3),
    "recheck-limits": (40125, 3),
    "control": (42014, 7),
}


def latency(case: str, seed: int, kind: str, index: int) -> int:
    """Draw the same nth RTT per request type regardless of queue order."""
    if case == "jitter":
        rng = random.Random(f"{seed}/{kind}/{index}")
        p = rng.random()
        if p < 0.8:
            return rng.randint(50, 350)
        if p < 0.95:
            return rng.randint(351, 2000)
        return rng.randint(2001, 10000)
    if not index:
        if kind == "pv" and case in ("slow-read", "late-read"):
            return 4000 if case == "slow-read" else 10000
        if kind == "urgent" and case == "late-write":
            return 10000
        if kind == "verify" and case == "slow-confirm":
            return 3100
    return 200


@dataclass(frozen=True)
class Exchange:
    kind: str
    epoch: int
    tx: int
    sent: int
    rtt: int
    watts: int | None = None

    def read_range(self) -> tuple[int, int]:
        if self.kind in BLOCK_READ:
            return BLOCK_READ[self.kind]
        addr = READ[self.kind]
        return addr, WORDS[addr]

    def request(self) -> bytes:
        if self.kind in WRITE:
            value = WRITE[self.kind] if self.watts is None else self.watts
            if type(value) is not int or not 0 <= value <= RATING:
                raise ValueError("Invalid simulated watt limit")
            return struct.pack(">BHHBI", 16, 40126, 2, 4, value)
        return struct.pack(">BHH", 3, *self.read_range())

    def decode(self, pdu: bytes) -> int | tuple[int, ...] | None:
        if self.kind in WRITE:
            if pdu != self.request()[:5]:
                raise ValueError("Bad simulated FC16 acknowledgement")
            return None
        address, count = self.read_range()
        n = 2 * count
        if len(pdu) != n + 2 or pdu[:2] != bytes([3, n]):
            raise ValueError("Bad simulated FC03 reply")
        if (address, count) in READ_BLOCKS:
            layout, _ = READ_BLOCKS[address, count]
            return layout.unpack_from(pdu, 2)
        return int.from_bytes(pdu[2:], "big")


class Device:
    """Keep the same plant across sessions. Only the fixture sees physical truth."""

    accepted_ms: int | None
    ramp_start_ms: int | None
    writes: list[int]
    zero_ms: int | None
    energy_ws: float

    def __init__(
        self,
        gradient: float,
        response_delay: int,
        loopback: bool,
        *,
        ramp_mode: str = "restart",
    ) -> None:
        # Retain throughout the experiment. No assumption of 42019 release.
        self.registers = _Registers(
            RATING,
            12000,
            gradient,
            90,
            True,
            1,
            response_delay=response_delay,
            ramp_mode=ramp_mode,
        )
        self.loopback = loopback
        self.channel = ExitStack()
        self.now = 0
        self.energy_ws = 0
        self.zero_ms = self.ramp_start_ms = self.accepted_ms = None
        self.writes = []

    def connect(self) -> None:
        self.channel.close()
        if self.loopback:
            self.client = self.channel.enter_context(_paired(self.registers))

    def advance(self, now: int) -> None:
        """Integrate the piecewise linear downward ramp exactly between events."""
        plant = self.registers.plant
        start = max(self.now, round(plant.ramp_start * 1000))
        ramp_ms = max(0, (plant.power - plant.limit) * 1000 / plant.ramp)
        if plant.limit == 0 and self.zero_ms is None and now >= start + ramp_ms:
            self.zero_ms = round(start + ramp_ms) - TRIP
        # The event loop splits intervals at the trip and at the energy horizon.
        if TRIP <= self.now < TRIP + WINDOW:
            moving = max(0, min(now - start, ramp_ms))
            tail = max(0, now - start - ramp_ms)
            self.energy_ws += plant.power * (now - self.now) / 1000
            self.energy_ws -= plant.ramp * moving * (moving / 2 + tail) / 1e6
        self.move(now)

    def move(self, now: int) -> None:
        """Advance AC output in either direction without the single-trip metrics."""
        plant = self.registers.plant
        start = max(self.now, round(plant.ramp_start * 1000))
        if now > start:
            step = plant.ramp * (now - start) / 1000
            delta = min(self.registers.available, plant.limit) - plant.power
            plant.power += max(-step, min(step, delta))
        self.now = now
        self.registers.second = now / 1000
        plant.observe(now / 1000)

    def exchange(self, op: Exchange) -> bytes:
        if self.loopback:
            reply = self.client._exchange(op.request())
        else:
            tx, pdu = _receive(io.BytesIO(_frame(op.tx, op.request())))
            reply = self.registers.respond(pdu)
            assert tx == op.tx
        if self.registers.pending is not None:
            cap = self.registers.pending
            self.registers.pending = None
            self.registers.plant.dispatch(self.now / 1000, cap)
            self.registers.arm_timer()
            self.writes.append(cap)
            if cap == 0:
                self.accepted_ms = self.now - TRIP
                self.ramp_start_ms = (
                    round(self.registers.plant.ramp_start * 1000) - TRIP
                )
        return _frame(op.tx, reply)


class Bench:
    """One in-flight request. Old sessions never regain control of the queue."""

    pending: Exchange | None
    ack_ms: int | None
    confirmed_ms: int | None
    events: Events
    counts: Counter[str]
    active: Exchange | None
    queue: list[str]
    trace: list[Row] | None
    blocked: str | None
    queue_ms: int | None

    def __init__(
        self,
        device: Device,
        case: str,
        seed: int,
        priority: bool,
        timeout: int,
        trace: bool,
    ) -> None:
        self.device = device
        self.case = case
        self.seed = seed
        self.priority = priority
        self.timeout = timeout
        self.trace = [] if trace else None
        self.events = []
        self.queue = []
        self.counts = Counter()
        self.now = self.seq = self.epoch = self.tx = 0
        self.reconnects = self.timeouts = self.late = self.suppressed = 0
        self.tripped = False
        self.online = True
        self.expected = RATING
        self.pending = self.active = self.blocked = None
        self.queue_ms = self.ack_ms = self.confirmed_ms = None

    def at(self, when: int, callback: Callable[..., Any], *args: Any) -> None:
        self.seq += 1
        heapq.heappush(self.events, (when, self.seq, callback, args))

    def log(self, event: str, op: Exchange | None = None, **fields: Any) -> None:
        if self.trace is not None:
            if op:
                fields.update(kind=op.kind, epoch=op.epoch, tx=op.tx)
            self.trace.append(dict(ms=self.now, event=event, **fields))

    def block(self, reason: str) -> None:
        self.blocked = self.blocked or reason
        self.queue.clear()
        self.log("blocked", reason=self.blocked)

    def enqueue(self, kind: str) -> None:
        self.log("enqueue", kind=kind)
        if kind == "urgent":
            self.tripped = True
            self.suppressed += self.queue.count("normal")
            self.queue = [k for k in self.queue if k != "normal"]
        if kind == "normal" and self.tripped:
            self.suppressed += 1
            return
        if self.blocked or kind in self.queue:
            return
        if kind in ("verify", "identity", "recheck") or (
            kind == "urgent" and self.priority
        ):
            self.queue.insert(0, kind)
        else:
            self.queue.append(kind)

    def send(self) -> None:
        if self.blocked or not self.online or self.active or not self.queue:
            return
        kind = self.queue[0]
        # Do not start a slow routine read while waiting for FC03 to become
        # meaningful. This applies to both policies, including ordinary cuts.
        if self.pending and kind != "verify":
            return
        self.queue.pop(0)
        self.tx = (self.tx + 1) & 0xFFFF
        delay = latency(self.case, self.seed, kind, self.counts[kind])
        self.counts[kind] += 1
        op = self.active = Exchange(kind, self.epoch, self.tx, self.now, delay)
        if kind == "urgent":
            self.queue_ms = self.now - TRIP
        self.log("send", op, rtt_ms=delay)
        # At an exact tie the device may accept a request before client timeout.
        self.at(self.now + delay // 2, self.deliver, op)
        self.at(self.now + self.timeout, self.expire, op)

    def deliver(self, op: Exchange) -> None:
        if self.active != op:
            self.log("undelivered", op)
            return
        reply = self.device.exchange(op)
        self.log("device", op)
        self.at(op.sent + op.rtt, self.receive, op, reply)

    def expire(self, op: Exchange) -> None:
        if self.active == op:
            self.log("timeout", op)
            self.timeouts += 1
            self.disconnect()

    def disconnect(self) -> None:
        self.log("disconnect", self.active)
        if self.pending or (self.active and self.active.kind in WRITE):
            self.block("ambiguous-write")
        self.device.channel.close()
        self.active = None
        self.online = False
        self.epoch += 1
        self.tx = 0
        self.queue = [k for k in self.queue if k == "urgent"]
        self.at(self.now + RECONNECT, self.reconnect, self.epoch)

    def reconnect(self, epoch: int) -> None:
        if self.epoch != epoch:
            return
        self.device.connect()
        self.reconnects += 1
        self.online = True
        self.log("reconnect", epoch=epoch)
        self.enqueue("identity")

    def receive(self, op: Exchange, frame: bytes) -> None:
        tx, pdu = _receive(io.BytesIO(frame))
        if self.epoch != op.epoch or op != self.active or tx != op.tx:
            self.late += 1
            self.log("ignored", op)
            return
        self.active = None
        value = op.decode(pdu)
        self.log("reply", op, value=value)
        if self.blocked:
            return
        if op.kind in WRITE:
            self._acknowledge(op)
        elif op.kind == "identity":
            if value != LAB_SERIAL:
                self.block("identity-mismatch")
            else:
                self.checks = 0
                self.enqueue("recheck")
        elif op.kind == "recheck":
            self._recheck(value)
        elif op.kind == "verify":
            self._verify_limit(value)
        elif op.kind == "limit" and value != self.expected and not self.pending:
            self.block("foreign-limit")

    def _verify_limit(self, value: int | tuple[int, ...] | None) -> None:
        if self.pending is None or value != WRITE[self.pending.kind]:
            self.block("foreign-limit")
        else:
            self.expected = value
            if self.pending.kind == "urgent":
                self.confirmed_ms = self.now - TRIP
            self.pending = None

    def _acknowledge(self, op: Exchange) -> None:
        self.pending = op
        if op.kind == "urgent":
            self.ack_ms = self.now - TRIP
        if self.now >= op.sent + CONFIRM:
            self.block("confirmation-timeout")
        else:
            self.at(self.now + 1000, self.enqueue, "verify")
            self.at(op.sent + CONFIRM, self.deadline, op)

    def _recheck(self, value: int | tuple[int, ...] | None) -> None:
        if value != self.expected:
            self.block("foreign-limit")
        else:
            self.checks += 1
            if self.checks < 2:
                self.enqueue("recheck")

    def deadline(self, op: Exchange) -> None:
        if self.pending == op and self.confirmed_ms is None:
            self.block("confirmation-timeout")

    def run(self) -> Row:
        self.device.connect()
        self._schedule_scenario()
        while self.events:
            now = self.events[0][0]
            if now > END:
                break
            self.now = now
            self.device.advance(now)
            while self.events and self.events[0][0] == now:
                _, _, fn, args = heapq.heappop(self.events)
                fn(*args)
            self.send()
        state = self.blocked or (
            "confirmed" if self.confirmed_ms is not None else "unresolved"
        )
        result = dict(
            case=self.case,
            seed=self.seed,
            policy="priority" if self.priority else "fifo",
            state=state,
            queue_ms=self.queue_ms,
            accepted_ms=self.device.accepted_ms,
            ack_ms=self.ack_ms,
            confirmed_ms=self.confirmed_ms,
            ramp_start_ms=self.device.ramp_start_ms,
            zero_ms=self.device.zero_ms,
            energy_10s_wh=round(self.device.energy_ws / 3600, 5),
            writes=self.device.writes,
            timeouts=self.timeouts,
            reconnects=self.reconnects,
            late_replies=self.late,
            suppressed=self.suppressed,
        )
        if self.trace is not None:
            result["trace"] = self.trace
        return result

    def _schedule_scenario(self) -> None:
        if self.case in ("inflight", "drop-write"):
            self.at(0, self.enqueue, "normal")
        else:
            self.at(200, self.enqueue, "normal")
        for t, kind in enumerate(("pv", "rating", "gradient", "limit")):
            self.at(t * 50, self.enqueue, kind)
        self.at(TRIP, self.enqueue, "urgent")
        self.at(500, self.enqueue, "normal")
        for t in range(3000, 15001, 3000):
            self.at(t, self.enqueue, "pv")
        if self.case in ("link-loss", "foreign", "replacement", "drop-write"):
            self.at(125, self.disconnect)
        if self.case == "foreign":
            self.at(500, self.device.registers.inject, "external-limit", 5000)
        if self.case == "replacement":
            self.at(500, self.device.registers.inject, "replace-device", 42)
        self.at(TRIP + WINDOW, self.log, "window-end")
        self.at(END, self.log, "end")


def simulate(
    case: str = "jitter",
    *,
    seed: int = 0,
    priority: bool = True,
    timeout_ms: int = 5000,
    gradient: float = 5,
    response_delay: int = 2,
    trace: bool = False,
    loopback: bool = False,
) -> Row:
    if not (
        case in CASES
        and type(seed) is int
        and type(priority) is bool
        and type(timeout_ms) is int
        and 100 <= timeout_ms <= 10000
        and type(loopback) is bool
        and type(trace) is bool
    ):
        raise ValueError("Invalid latency scenario")
    device = Device(gradient, response_delay, loopback)
    try:
        result = Bench(device, case, seed, priority, timeout_ms, trace).run()
        result.update(
            gradient=gradient, response_delay_s=response_delay, timeout_ms=timeout_ms
        )
        return result
    finally:
        device.channel.close()


def summarize(rows: list[Row]) -> Row:
    def distribution(key: str) -> Row:
        values = sorted(r[key] for r in rows if r[key] is not None)

        def percentile(p: int) -> float | None:
            return values[math.ceil(len(values) * p / 100) - 1] if values else None

        return dict(
            count=len(values),
            p50=percentile(50),
            p95=percentile(95),
            max=percentile(100),
        )

    return dict(
        states=Counter(r["state"] for r in rows),
        missed_3s=sum(
            r["confirmed_ms"] is None or r["confirmed_ms"] > 3000 for r in rows
        ),
        timeouts=sum(r["timeouts"] for r in rows),
        late_replies=sum(r["late_replies"] for r in rows),
        **{
            k: distribution(k)
            for k in (
                "queue_ms",
                "accepted_ms",
                "ack_ms",
                "confirmed_ms",
                "zero_ms",
                "energy_10s_wh",
            )
        },
    )


def compare(
    runs: int,
    *,
    seed: int = 0,
    timeout_ms: int = 5000,
    gradient: float = 5,
    response_delay: int = 2,
) -> Row:
    if type(runs) is not int or not 1 <= runs <= 10000 or type(seed) is not int:
        raise ValueError("Expected 1..10000 paired runs and integer seed")
    options: Row = dict(
        timeout_ms=timeout_ms, gradient=gradient, response_delay=response_delay
    )
    results: Row = dict(
        runs=runs,
        seed=seed,
        timeout_ms=timeout_ms,
        gradient=gradient,
        response_delay_s=response_delay,
    )
    times = []
    for priority in (False, True):
        rows = [
            simulate("jitter", priority=priority, seed=i, **options)
            for i in range(seed, seed + runs)
        ]
        results[rows[0]["policy"]] = summarize(rows)
        times.append([r["accepted_ms"] for r in rows])
    paired = dict(faster=0, slower=0, equal=0, missing=0)
    for fifo, priority in zip(*times):
        if fifo is None or priority is None:
            paired["missing"] += 1
        elif fifo == priority:
            paired["equal"] += 1
        else:
            paired["faster" if priority < fifo else "slower"] += 1
    return dict(**results, paired_acceptance=paired)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--case", choices=CASES)
    source.add_argument("--compare", type=int, metavar="RUNS")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=5)
    parser.add_argument("--response-delay", type=int, default=2)
    parser.add_argument("--timeout-ms", type=int, default=5000)
    parser.add_argument("--fifo", action="store_true")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--loopback", action="store_true")
    args = parser.parse_args()
    options = dict(
        seed=args.seed,
        gradient=args.gradient,
        response_delay=args.response_delay,
        timeout_ms=args.timeout_ms,
    )
    try:
        if args.compare is not None:
            if args.trace or args.fifo or args.loopback:
                parser.error(
                    "Paired comparisons use both in-memory policies without trace"
                )
            result = compare(args.compare, **options)
        else:
            result = simulate(
                args.case or "jitter",
                priority=not args.fifo,
                loopback=args.loopback,
                trace=args.trace,
                **options,
            )
        print(json.dumps(result, allow_nan=False, indent=2))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
