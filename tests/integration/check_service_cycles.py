"""Run repeatedly through the actual CLI with GLib and synthetic endpoints."""

import argparse
import gc
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from gi.repository import GLib

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from driver_lab.glib_worker import GLibWorker  # noqa: E402
from driver_lab.monitoring import monitor  # noqa: E402
from driver_lab.service import (  # noqa: E402
    FakeSettingsForService,
    FakeConnectorForService,
    m,
)


class Cycle:
    def __init__(self):
        self.events = []
        self.settings = FakeSettingsForService()
        self.settings.values.update(modbus_host="lab.invalid", update_time_ms=1000)
        self.settings.dbus_conn = SimpleNamespace(
            close=lambda: self.events.append("close")
        )

    def device(self, **kwargs):
        device = FakeConnectorForService()
        device.getStaticData = lambda **kw: dict(
            Model="M3",
            ModelID=1,
            SN="lab",
            PN="part",
            FirmwareVersion="1",
            SoftwareVersion="1",
            HardwareVersion="1",
        )
        device.set_phase_type = lambda _: None
        device.invSun2000 = SimpleNamespace(
            disconnect=lambda: self.events.append("disconnect")
        )
        self.device_calls = device
        return device

    def run(self):
        constructor = m.DbusSun2000Service

        def service(**kwargs):
            instance = constructor(**kwargs)
            self.loop = kwargs["timeout_add"].__self__
            deadline = time.monotonic() + 3

            def observe():
                assert time.monotonic() < deadline
                if instance._dbusservice.paths["/Diagnostics/SuccessCount"] != 1:
                    return True
                assert instance._dbusservice.paths["/Ac/Power"] == 100
                self.events.append("published")
                self.settings.request_restart()
                return False

            self.loop.timer(1, instance._update)
            self.loop.timer(2, observe)
            return instance

        with (
            patch.object(m, "HuaweiSUN2000Settings", lambda: self.settings),
            patch.object(m.bootstrap, "ModbusDataCollector2000Delux", self.device),
            patch.object(m, "DbusSun2000Service", service),
        ):
            m.main()
        assert self.loop.stopping and not self.loop._sources
        assert self.events == ["published", "disconnect", "close"]
        assert self.device_calls.calls == 1
        assert not any(t.name in ("modbus", "history") for t in threading.enumerate())


def check_watchdog_before_idle():
    """Complete the PV read with the GLib idle reply still in the queue."""
    worker = GLibWorker()
    service, _, reads, timer = monitor(None, worker, health=False)
    with worker.install(service.watchdog):
        timer.func()
        pending = service._cycle._pending_read
        assert pending.future.result(2)["/Ac/Power"] == 14000
        service.watchdog()
        worker.drain()
        assert not worker.pending and worker.peak == 1
        assert service._cycle.last_recovery == "pv"
        assert service._dbusservice.paths["/Diagnostics/SuccessCount"] == 1
        assert reads.count("pv") == 1 and timer.ms > 0


def main(count):
    if not __debug__ or count < 1:
        raise ValueError("Run with assertions and a positive cycle count")

    def descriptors():
        return len(list(Path("/proc/self/fd").iterdir()))

    start = time.monotonic()
    with (
        patch.object(m.lifecycle, "GLib", GLib),
        patch.object(m, "DBusGMainLoop", lambda **kw: None),
        patch.object(m, "_configure_logging", lambda: None),
        patch.object(
            m.pv_diagnostics, "CONFIG", Path("/tmp/nonexistent-lab-config.json")
        ),
    ):
        Cycle().run()  # Warm up the process-wide GLib event source.
        gc.collect()
        baseline = descriptors()
        for index in range(count):
            Cycle().run()
            if index % 100 == 99:
                print(f"Completed {index+1} cycles", flush=True)
        gc.collect()
        difference = descriptors() - baseline
        assert difference == 0, difference
    print(
        json.dumps(
            dict(
                cycles=count,
                fd_delta=difference,
                seconds=round(time.monotonic() - start, 2),
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cycles", type=int, default=1000)
    check_watchdog_before_idle()
    main(parser.parse_args().cycles)
