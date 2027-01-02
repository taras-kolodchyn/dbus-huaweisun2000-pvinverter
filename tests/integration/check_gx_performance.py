"""Benchmark both VictronReader paths on the same isolated Venus session bus."""

from contextlib import ExitStack
import json
from math import ceil
import os
from pathlib import Path
import resource
from select import select
import subprocess
import sys
import time

import dbus
from gi.repository import GLib

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]
from check_venus_ess import gx_services, private_bus  # noqa: E402
from private_dbus import drain_private_bus, unexport_service  # noqa: E402
from simulate_victron_shadow import gx_sample  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_reader import VictronReader  # noqa: E402


class MeteredBus:
    def __init__(self, connection):
        self.calls = 0
        self.add_signal_receiver = connection.add_signal_receiver
        self._call = connection.call_async

    def call_async(self, owner, path, interface, method, *args, **kwargs):
        assert path != "/" and method in ("GetValue", "ListNames", "GetNameOwner")
        self.calls += 1
        self._call(owner, path, interface, method, *args, **kwargs)


def poll(reader):
    loop = GLib.MainLoop()
    reader.bus.calls = 0
    results = []

    def complete():
        results.append(reader.snapshot)
        loop.quit()

    def timeout():
        loop.quit()
        return True

    timer = GLib.timeout_add(2500, timeout)
    try:
        started = time.perf_counter()
        reader.poll(complete)
        if not results:
            loop.run()
        duration = time.perf_counter() - started
    finally:
        GLib.source_remove(timer)
    assert len(results) == 1 and reader.snapshot is not None
    assert reader.snapshot.values == gx_sample(), reader.snapshot
    return duration * 1000


def drain(pipe, *, first=False):
    """Count bytes on the dedicated daemon. Never collect a system bus trace."""
    assert select([pipe], [], [], 3)[0], "private bus monitor timed out"
    size = 0
    while True:
        packet = os.read(pipe.fileno(), 65536)
        assert packet, "unexpected monitor exit"
        size += len(packet)
        if not select([pipe], [], [], 0.1 if first else 0.05)[0]:
            return size


def wire_sizes(address, readers):
    # Measure serialized calls and replies separately from the latency run.
    with subprocess.Popen(
        ["dbus-monitor", "--address", address, "--binary"],
        stdout=subprocess.PIPE,
        bufsize=0,
    ) as process:
        try:
            drain(process.stdout, first=True)
            sizes = {}
            for name, reader in readers.items():
                poll(reader)
                sizes[name] = drain(process.stdout)
            return sizes
        finally:
            process.terminate()


def resident_kib():
    return (
        int(Path("/proc/self/statm").read_text().split()[1])
        * os.sysconf("SC_PAGE_SIZE")
        // 1024
    )


def benchmark(readers, sizes):
    times = {name: [] for name in readers}
    cpu = dict.fromkeys(readers, 0.0)
    peak = dict.fromkeys(readers, 0)
    start = resident_kib()
    for i in range(100):
        # Alternate order to limit thermal and scheduling bias.
        for name in (list(readers) if i % 2 else reversed(readers)):
            reader = readers[name]
            before = time.process_time()
            times[name].append(poll(reader))
            cpu[name] += time.process_time() - before
            peak[name] = max(peak[name], resident_kib())
    report = {}
    for name, values in times.items():
        values.sort()
        report[name] = {
            "polls": len(values),
            "calls": readers[name].bus.calls,
            "bytes": sizes[name],
            "cpu_ms_per_poll": round(cpu[name] * 1000 / len(values), 3),
            "peak_sampled_rss_kib": peak[name],
            **{
                f"p{q}_ms": round(values[ceil(q * len(values) / 100) - 1], 3)
                for q in (50, 95, 99)
            },
        }
    report["rss_growth_kib"] = resident_kib() - start
    report["process_max_rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return report


def check():
    from dbus_huaweisun2000_pvinverter.samples import number

    assert number(dbus.Boolean(True)) is number(dbus.Boolean(False)) is None
    assert number(dbus.Double(99.9)) == 99.9 and number(dbus.Int32(0)) == 0
    with ExitStack() as stack:
        address = stack.enter_context(private_bus())
        stack.callback(drain_private_bus)
        services, connections = gx_services(address)
        for bus in connections:
            stack.callback(bus.close)
        for service in services:
            stack.callback(unexport_service, service)
        readers = {}
        for mode in ("scalar", "grouped"):
            client = dbus.bus.BusConnection(address)
            stack.callback(client.close)
            reader = VictronReader(MeteredBus(client), grouped=mode == "grouped")
            stack.callback(reader.close)
            readers[mode] = reader
            for _ in range(5):
                poll(reader)
        report = benchmark(readers, wire_sizes(address, readers))
        # Wider VE.Bus exports must not force a costly /Ac read on every pass.
        for i in range(60):
            services[3].add_path(f"/Ac/Extra/Value{i}", i, writeable=False)
        poll(readers["grouped"])
        wide = wire_sizes(address, readers)
        report["wide_tree"] = dict(
            calls=readers["grouped"].bus.calls,
            scalar_bytes=wide["scalar"],
            grouped_bytes=wide["grouped"],
        )
        print(json.dumps(report, sort_keys=True), flush=True)
        assert report["wide_tree"]["calls"] == 62
        assert wide["grouped"] <= wide["scalar"]
        base, current = report["scalar"], report["grouped"]
        assert base["calls"] == 74 and current["calls"] <= base["calls"] * 0.75
        assert current["bytes"] <= base["bytes"]
        # Noisy shared CI machines need headroom. Never relax the GX deadline.
        assert current["p95_ms"] <= max(100, base["p95_ms"] * 2)
        assert current["p99_ms"] < 1000
        assert current["cpu_ms_per_poll"] <= max(25, base["cpu_ms_per_poll"] * 1.5)
        assert report["rss_growth_kib"] < 16384


if __name__ == "__main__":
    check()
