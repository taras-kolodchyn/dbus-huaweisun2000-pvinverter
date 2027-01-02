"""Exercise actual supervisor replacement on loopback in the disposable Venus lab."""

from pathlib import Path
import os
import socketserver
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve()
sys.path[:0] = [
    str(HERE.parent),
    str(HERE.parents[2] / "src"),
    str(HERE.parents[2] / "tools"),
    str(HERE.parents[2] / "tests"),
]
from check_pymodbus import (  # noqa: E402
    REGISTERS,
    ModbusDataCollector2000Delux,
    RegisterServer,
    Sun2000,
)


class StallingDongle(RegisterServer):
    def setup(self):
        self.server.connections += 1
        self.server.active += 1
        self.server.peak = max(self.server.peak, self.server.active)
        self.first = self.server.connections == 1

    def finish(self):
        self.server.active -= 1

    def receive(self, count):
        self.request.settimeout(25)
        data = super().receive(count)
        if data and count == 5 and self.first and self.server.mode == "modbus":
            function, address, _ = struct.unpack(">BHH", data)
            if address == 32064:
                # Leave the second PV read unanswered until the process exits.
                self.server.functions.append(function)
                (self.server.root / "blocked").touch()
                assert self.request.recv(1) == b""
                return None
        return data


def child(port):
    from gi.repository import GLib
    from driver_lab.service import FakeSettingsForService, m

    mode = Path("mode").read_text()
    recovering = Path("guard").exists()
    settings = FakeSettingsForService()
    settings.values.update(
        modbus_host="127.0.0.1", modbus_port=port, modbus_unit=7, update_time_ms=250
    )
    settings.dbus_conn = SimpleNamespace(close=lambda: None)
    m.lifecycle.GLib = GLib
    m.DBusGMainLoop = lambda **kw: None
    m.HuaweiSUN2000Settings = lambda: settings
    m.recovery.STATE = Path("guard")
    m.pv_diagnostics.CONFIG = Path("no-health-config")
    constructor = m.DbusSun2000Service

    def collector(**kw):
        inv = Sun2000(
            host="127.0.0.1", port=port, modbus_unit=7, timeout=30, wait=0, retries=1
        )
        return ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)

    def service(**kw):
        driver = constructor(**kw)
        paths = driver._dbusservice.paths

        def check():
            if paths["/Ac/Power"] == 5800:
                assert paths["/Serial"] == "A001"
                assert "/Ac/PowerLimit" not in paths
                output = Path("recovered" if recovering else "initial")
                if not output.exists():
                    output.write_text(str(os.getpid()))
            if mode == "modbus" and Path("blocked").exists() and not recovering:
                # Accelerate only the in-flight age, keeping the real GLib
                # watchdog, shutdown deadline and restart cooldown.
                watch = driver._cycle._watch
                watch.started = time.monotonic() - 301
            return True

        def block_glib():
            assert Path("initial").exists()
            assert m.recovery._load().expected.rating == 30000
            if mode == "lock":
                lock = Lock()
                with lock:
                    Path("blocked").touch()
                    lock.acquire()
            else:
                from dbus.bus import BusConnection

                address = Path("address").read_text()
                assert address.startswith("unix:")
                conn = BusConnection(address)
                peer = conn.get_object("test.hung", "/Connected", introspect=False)
                Path("blocked").touch()
                peer.GetValue(dbus_interface="com.victronenergy.BusItem", timeout=20)
            raise AssertionError("Expected a blocked main loop")

        if not recovering and mode != "modbus":
            kw["timeout_add"](1400, block_glib)
        kw["timeout_add"](10, check)
        return driver

    m.bootstrap.ModbusDataCollector2000Delux = collector
    m.DbusSun2000Service = service
    m.main()


def check(root, server, mode):
    server.mode = mode
    (root / "mode").write_text(mode)
    server.active = server.peak = server.connections = 0
    server.functions = []
    server.root = root
    server.registers = dict(REGISTERS)
    for base, text in ((30000, b"SUN2000-30KTL-M3"), (30015, b"A001"), (30035, b"v1")):
        for i, (word,) in enumerate(struct.iter_unpack(">H", text)):
            server.registers[base + i] = word
    for n in (*range(30000, 30073), *range(31000, 31015)):
        server.registers.setdefault(n, 0)
    run = root / "run"
    launcher = "--parent " if mode != "modbus" else ""
    run.write_text(
        f'#!/bin/sh\nexec python3 -IB "{HERE}" {launcher}{server.server_address[1]}\n'
    )
    run.chmod(0o700)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    proc = subprocess.Popen(["supervise", str(root)])
    try:
        deadline = time.monotonic() + 36
        while not (root / "recovered").exists():
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.05)
        assert (root / "initial").read_text() != (root / "recovered").read_text()
        assert (root / "blocked").exists()
    finally:
        subprocess.run(["svc", "-dx", str(root)], check=True, timeout=5)
        proc.wait(13)
        server.shutdown()
        worker.join(2)
    assert server.connections == 2 and server.peak == 1
    assert set(server.functions) == {3}
    assert not (root / "guard").exists()
    print(f"Recovered {mode} under supervise with FC03 only and no socket overlap")


if __name__ == "__main__":
    if len(sys.argv) == 2:
        child(int(sys.argv[1]))
    elif len(sys.argv) == 3:
        from dbus_huaweisun2000_pvinverter import process_watchdog as guard

        raise SystemExit(
            guard.main(
                Path("."),
                [sys.executable, "-IB", str(HERE), sys.argv[2]],
                guard.Policy(first=8, interval=2),
            )
        )
    else:
        from dbus.bus import BusConnection
        from simulate_dbus_power_limit import private_bus

        with private_bus() as address:
            unresponsive = BusConnection(address)
            unresponsive.request_name("test.hung")
            for mode in ("modbus", "lock", "dbus"):
                with (
                    TemporaryDirectory() as tmp,
                    socketserver.ThreadingTCPServer(
                        ("127.0.0.1", 0), StallingDongle
                    ) as lab,
                ):
                    (Path(tmp) / "address").write_text(address)
                    check(Path(tmp), lab, mode)
            unresponsive.close()
