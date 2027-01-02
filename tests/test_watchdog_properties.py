"""Combine transport loss, D-Bus unavailability and watchdog ordering."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given, settings, strategies as st

from driver_lab.clock import VirtualClock, VirtualWorker
from driver_lab.monitoring import monitor


def check_offline(paths, failures):
    assert paths["/Connected"] == 0
    assert paths["/Diagnostics/FailureCount"] == failures
    assert paths["/Diagnostics/ConsecutiveFailures"] == failures
    for item in (
        "Ac/Power",
        "Diagnostics/SmartMeter/Power",
        "Diagnostics/PowerReadiness/R40125/Value",
        "Diagnostics/Shadow/Total/Limit",
        "Diagnostics/Shadow/PerPhase/Limit",
        "Diagnostics/Shadow/Victron/Limit",
    ):
        assert paths["/" + item] is None


# Include the two separate boundaries of the previous sample and active worker.
delay_ms = st.one_of(
    st.sampled_from([0, 1, 11999, 12000, 12001, 300000]), st.integers(0, 18000)
)


@settings(
    max_examples=1500 if os.environ.get("HUAWEI_STRESS") == "1" else 125,
    deadline=None,
    print_blob=True,
)
@given(
    previous_age=st.integers(1, 12),
    faults=st.lists(
        st.tuples(delay_ms, st.booleans(), st.integers(0, 6)), min_size=1, max_size=5
    ),
)
def test_failed_cycles_are_counted_once_and_publish_on_bus_recovery(
    previous_age, faults
):
    worker = VirtualWorker()
    with (
        TemporaryDirectory() as tmp,
        VirtualClock().install() as clock,
        worker.install(),
    ):
        service, device, reads, timer = monitor(Path(tmp), worker, health=False)
        service.diagnostics.meter._clock = service.diagnostics.probe.clock = (
            clock.monotonic
        )
        bus = service._dbusservice
        tick = timer.calls[0][1]
        good = device.getData
        timer.func()
        worker.drain()
        assert bus.paths["/Ac/Power"] == 14000
        device.getData = lambda: None
        clock.now += previous_age

        for count, (duration, tick_first, outage) in enumerate(faults, 1):
            timer.func()
            bus.offline = bool(outage)
            clock.now += duration / 1000
            if tick_first:
                tick()
                service._update()
            worker.drain()
            original = (reads.copy(), timer.calls.copy())
            for _ in range(outage):
                clock.now += 1
                tick()
            bus.offline = False
            tick()
            tick()
            check_offline(bus.paths, count)
            assert (reads, timer.calls) == original
            assert not worker.work and not worker.callbacks
            assert timer.ms == min(30000, 5000 * 2 ** (count - 1))
            clock.now += timer.ms / 1000

        device.getData = good
        timer.func()
        worker.drain()
        tick()
        assert timer.ms == 1000 and worker.peak == 1
        assert bus.paths["/Ac/Power"] == 14000
        assert bus.paths["/Diagnostics/FailureCount"] == len(faults)
        assert bus.paths["/Diagnostics/ConsecutiveFailures"] == 0
        assert bus.paths["/Diagnostics/Shadow/Total/Limit"] == 14000
        assert "/Ac/PowerLimit" not in bus.paths
