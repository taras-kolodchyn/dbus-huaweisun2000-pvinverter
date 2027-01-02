"""Real GLib, worker threads and POSIX signals, entirely synthetic devices.

Run in the network-disabled Venus container. Every file lives under a private
temporary directory. No system bus, device configuration or TCP client is used.
"""

from datetime import UTC
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from gi.repository import GLib

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from driver_lab.service import FakeSettingsForService, m  # noqa: E402
from driver_lab.bus import FakeDBus  # noqa: E402
from dbus_huaweisun2000_pvinverter import diagnostics  # noqa: E402
from dbus_huaweisun2000_pvinverter.history import write_snapshot  # noqa: E402
from dbus_huaweisun2000_pvinverter.device_worker import DeviceWorker  # noqa: E402
from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter  # noqa: E402


def settings():
    result = FakeSettingsForService()
    result.values.update(smart_meter=2, shadow_mode=1, update_time_ms=250)
    result.dbus_conn = object()
    result.get_indicator_instance = lambda: 101
    result.get_meter_timezone = lambda: UTC
    return result


def meter(*args, **kwargs):
    raw = bytearray(78)
    raw[1] = raw[51] = raw[77] = 1
    return bytes(raw)


def check_result(delay, events, stale, maximum_lag):
    assert maximum_lag < 1 and stale == (delay >= 30)
    if delay >= 5:
        assert "slow" in events


def scenario(folder, delay):
    start = time.monotonic()
    regular = []
    events = []
    reading = threading.Event()
    returned = threading.Event()
    written = threading.Event()
    stale = False
    maximum_lag = 0.0
    reads = 0

    def sample():
        nonlocal reads
        reads += 1
        if reads == 2:
            reading.set()
            # With a long disk stall allow a separate real watchdog timeout.
            time.sleep(15 if delay >= 30 else 0.5)
            returned.set()
        return {
            "/Ac/Power": 14000,
            "/Ac/MaxPower": 30000,
            "/Ac/NumberOfPhases": 3,
            "/Diagnostics/DeviceStatus": 512,
        }

    def slow_disk(path, raw):
        assert threading.current_thread() is not threading.main_thread()
        time.sleep(delay)
        write_snapshot(path, raw)
        written.set()

    def observe():
        nonlocal maximum_lag, stale
        now = time.monotonic()
        if regular:
            maximum_lag = max(maximum_lag, now - regular[-1] - 0.1)
        regular.append(now)
        assert "/Ac/PowerLimit" not in paths
        if reading.is_set() and not returned.is_set() and paths["/Connected"] == 0:
            assert paths["/Ac/Power"] is None
            assert paths["/Diagnostics/SmartMeter/Power"] is None
            assert paths["/Diagnostics/Shadow/Total/Limit"] is None
            assert not written.is_set()
            stale = True
        state = paths["/Diagnostics/Storage/State"]
        if not events or state != events[-1]:
            events.append(state)
        if now - start > delay + 10:
            raise TimeoutError("monitoring did not recover")
        if (
            written.is_set()
            and returned.is_set()
            and paths["/Connected"]
            and state == "idle"
        ):
            os.kill(os.getpid(), signal.SIGTERM)
            return False
        return True

    path = folder / f"history-{delay}.json"
    with (
        patch.object(m.lifecycle, "GLib", GLib),
        patch.object(diagnostics, "STATE_FILE", path),
        m.lifecycle.Lifecycle() as run,
        HistoryWriter(write=slow_disk) as writer,
        DeviceWorker(lambda: None) as pool,
    ):
        service = m.DbusSun2000Service(
            "test.simulated",
            settings(),
            m._build_dbus_paths(),
            SimpleNamespace(
                getData=sample,
                invSun2000=SimpleNamespace(read_range=meter),
                discard_sample=lambda: None,
            ),
            service_factory=FakeDBus,
            timeout_add=run.timer,
            post=run.post,
            writer=writer,
            read_executor=pool,
        )
        paths = service._dbusservice.paths
        run.timer(100, observe)
        run.run()
        assert run.stopping
        assert writer.status().failures == 0
        assert paths["/Diagnostics/FailureCount"] == int(delay >= 30)
        assert paths["/Ac/Power"] == 14000
    assert path.read_bytes() == path.with_name(path.name + ".bak").read_bytes()
    check_result(delay, events, stale, maximum_lag)
    print(
        json.dumps(
            dict(
                disk_delay_s=delay,
                heartbeat_count=len(regular),
                max_lag_ms=round(maximum_lag * 1000, 2),
                cleared_before_reply=stale,
                storage=events,
                reads=reads,
            )
        ),
        flush=True,
    )


def main():
    if not __debug__:
        raise RuntimeError("Assertions are required")
    with TemporaryDirectory() as folder:
        for delay in (0.1, 1, 5, 60):
            scenario(Path(folder), delay)


if __name__ == "__main__":
    main()
