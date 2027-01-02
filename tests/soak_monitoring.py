"""Run the real polling coordinator with synthetic devices and bounded telemetry."""

import argparse
import gc
import json
import logging
import math
import os
from pathlib import Path
import resource
import sys
import time
from collections import Counter
from contextlib import ExitStack
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from driver_lab.clock import VirtualClock, VirtualWorker  # noqa: E402
from driver_lab.modbus import FakeModbus  # noqa: E402
from driver_lab.monitoring import monitor  # noqa: E402


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def file_count():
    return len(os.listdir("/proc/self/fd" if sys.platform == "linux" else "/dev/fd"))


def peak_rss():
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(value / (1024**2 if sys.platform == "darwin" else 1024), 2)


class Latency:
    """Constant space. Every bucket spans a power of two in microseconds."""

    def __init__(self):
        self.buckets = Counter()
        self.maximum = 0

    def add(self, seconds):
        self.buckets[math.ceil(seconds * 1e6).bit_length()] += 1
        self.maximum = max(self.maximum, seconds)

    def p99(self):
        n = math.ceil(sum(self.buckets.values()) * 0.99)
        for bits, count in sorted(self.buckets.items()):
            n -= count
            if n <= 0:
                return (2**bits - 1) / 1000
        return 0


class Session:
    """One in-memory client. Reconnects occur only on a subsequent PV poll."""

    def __init__(self, sample, stall):
        self.stall = stall
        self.sample = sample
        self.client = FakeModbus("offline.invalid", 0, 0)
        self.peak = 0
        self.fault = None

    def read(self):
        if not self.client.is_socket_open():
            self.client.connect()
            active = self.client.connect_calls - self.client.close_calls
            self.peak = max(self.peak, active)
            require(active == 1, "overlapping sessions")
        if self.fault:
            self.client.close()
            if self.fault == "error":
                raise TimeoutError("simulated disconnect")
            if self.fault != "late":
                return None
            self.stall()
        return self.sample()

    def close(self):
        self.client.close()
        require(
            self.client.connect_calls == self.client.close_calls, "unclosed session"
        )


class Soak:
    mode = "virtual"

    def __init__(self, path, worker, clock, seconds, outages):
        svc, device, self.reads, self.timer = monitor(
            path, worker, interval=2000, health=False
        )
        svc.diagnostics.meter._clock = svc.diagnostics.probe.clock = clock.monotonic
        self.bus = svc._dbusservice
        self.session = Session(device.getData, self.stall)
        device.getData = self.session.read
        self.tick = self.timer.calls[0][1]
        self.worker, self.clock = worker, clock
        self.start = clock.now
        self.seconds, self.outages = seconds, outages
        self.polls = self.failures = self.recoveries = self.late = self.retries = 0
        self.recovery = None
        self.deadline_checks = 0
        self.longest = 0
        self.latency = Latency()
        self.resources = []

    @property
    def elapsed(self):
        return self.clock.now - self.start

    def fault(self):
        if self.failures == self.outages:
            return None
        due = self.seconds * (self.failures + 1) / (self.outages + 1)
        if self.elapsed < due:
            return None
        return ("lost", "error", "bus", "late")[self.failures % 4]

    def stall(self):
        self.advance(15000)
        self.check_offline()
        self.deadline_checks += 1

    def advance(self, ms):
        for _ in range(ms // 1000):
            self.clock.now += 1
            self.tick()

    def poll(self):
        fault = self.session.fault = self.fault()
        self.polls += 1
        self.timer.calls.clear()
        self.reads.clear()
        self.timer.func()
        if fault:
            require(self.recovery is None, "overlapping injected outages")
            self.recovery = self.elapsed
            self.failures += 1
        if fault == "late":
            self.late += 1
        self.bus.offline = fault == "bus"
        self.worker.drain()
        require(
            self.deadline_checks == self.late, "worker returned before observed expiry"
        )
        if self.bus.offline:
            self.bus.offline = False
            self.tick()
            self.retries += 1
        require(len(self.timer.calls) == 1, "lost or duplicated poll timer")
        paths = self.bus.paths
        require("/Ac/PowerLimit" not in paths, "control exposed")
        require(
            paths["/Diagnostics/FailureCount"] == self.failures, "wrong failure count"
        )
        if fault:
            self.check_offline()
            require(self.timer.ms == 5000, "incorrect backoff")
        else:
            require(
                paths["/Connected"] == 1 and paths["/Ac/Power"] == 14000, "PV missing"
            )
            require(0 < self.timer.ms <= 2000, "regular polling did not resume")
            if self.recovery is not None:
                self.longest = max(self.longest, self.elapsed - self.recovery)
                self.recoveries += 1
                self.recovery = None

    def check_offline(self):
        paths = self.bus.paths
        require(paths["/Connected"] == 0, "lost device still connected")
        for key in (
            "Ac/Power",
            "Diagnostics/SmartMeter/Power",
            "Diagnostics/Shadow/Total/Limit",
            "Diagnostics/Shadow/PerPhase/Limit",
            "Diagnostics/Shadow/Victron/Limit",
            "Diagnostics/PowerReadiness/R40125/Value",
        ):
            require(paths["/" + key] is None, "retained " + key)

    def sample_resources(self):
        gc.collect()
        self.resources.append(
            dict(
                second=int(self.elapsed),
                fds=file_count(),
                blocks=sys.getallocatedblocks(),
                peak_rss_mib=peak_rss(),
            )
        )

    def check_idle(self):
        require(not self.worker.work and not self.worker.callbacks, "orphaned work")

    def run(self):
        self.sample_resources()
        while self.elapsed + self.timer.ms / 1000 <= self.seconds:
            self.advance(self.timer.ms)
            start = time.perf_counter()
            self.poll()
            self.latency.add(time.perf_counter() - start)
            if self.elapsed >= len(self.resources) * self.seconds / 20:
                self.sample_resources()
        self.session.close()
        self.sample_resources()
        require(self.outages == self.failures == self.recoveries, "incomplete recovery")
        self.check_idle()
        fds = self.resources[-1]["fds"] - self.resources[0]["fds"]
        peak_delta = (
            max(sample["fds"] for sample in self.resources) - self.resources[0]["fds"]
        )
        require(fds == 0 and peak_delta == 0, "file descriptor count changed")
        growth = (
            self.resources[-1]["blocks"]
            - self.resources[min(2, len(self.resources) - 2)]["blocks"]
        )
        require(growth <= 4096, "allocated blocks keep growing after warmup")
        return dict(
            result="pass",
            clock=self.mode,
            block_growth=growth,
            seconds=self.seconds,
            polls=self.polls,
            outages=self.outages,
            failures=self.failures,
            recoveries=self.recoveries,
            late_replies=self.late,
            offline_retries=self.retries,
            max_recovery_s=self.longest,
            peak_in_flight=self.worker.peak,
            fd_delta=fds,
            fd_peak_delta=peak_delta,
            deadline_checks=self.deadline_checks,
            session_peak=self.session.peak,
            session_final=self.session.client.connect_calls
            - self.session.client.close_calls,
            p99_cycle_ms=self.latency.p99(),
            max_cycle_ms=round(self.latency.maximum * 1000, 3),
            resources=self.resources,
        )


class WallSoak(Soak):
    mode = "glib"

    def stall(self):
        # Executed only in the background thread.
        time.sleep(15)

    def advance(self, ms):
        self.worker.advance(ms)

    def heartbeat(self):
        self.tick()
        if (
            self.session.fault == "late"
            and self.worker.pending
            and self.deadline_checks < self.late
            and self.recovery is not None
            and self.elapsed - self.recovery > 12.1
        ):
            self.check_offline()
            self.deadline_checks += 1
        return True

    def check_idle(self):
        require(not self.worker.pending, "orphaned GLib work")

    def run(self):
        with self.worker.install(self.heartbeat):
            result = super().run()
            remaining = self.seconds - self.elapsed
            if remaining > 0:
                self.advance(math.ceil(remaining * 1000))
        result["heartbeat_count"] = self.worker.ticks
        result["max_heartbeat_lag_ms"] = round(self.worker.jitter * 1000, 3)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--realtime",
        action="store_true",
        help="use GLib and a real worker in the offline Venus image",
    )
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--outages", type=int)
    args = parser.parse_args()
    if args.seconds is None:
        args.seconds = (1 if args.realtime else 30) * 86400
    if args.outages is None:
        args.outages = (
            args.seconds // 300
            if args.realtime
            else args.seconds * 10000 // (30 * 86400)
        )
    if (
        args.seconds < 2
        or args.outages < 0
        or (args.outages and args.seconds < 24 * (args.outages + 1))
    ):
        parser.error("Allow at least 24 seconds per failure and recovery window")
    with ExitStack() as stack:
        path = Path(stack.enter_context(TemporaryDirectory()))
        if args.realtime:
            from driver_lab.glib_worker import GLibWorker

            worker = GLibWorker()
            lab = WallSoak(path, worker, worker, args.seconds, args.outages)
        else:
            worker = VirtualWorker()
            clock = stack.enter_context(VirtualClock().install())
            stack.enter_context(worker.install())
            lab = Soak(path, worker, clock, args.seconds, args.outages)
        stack.callback(logging.disable, logging.root.manager.disable)
        logging.disable(logging.CRITICAL)
        started = time.perf_counter()
        cpu = time.process_time()
        result = lab.run()
        result["runtime_s"] = round(time.perf_counter() - started, 3)
        result["cpu_s"] = round(time.process_time() - cpu, 3)
        print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
