"""FC03 only. Private D-Bus, loopback TCP, real GLib and optional pinned hub4control."""

import argparse
from contextlib import contextmanager, ExitStack
import json
from pathlib import Path
import socketserver
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time

import dbus

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "src")]
from check_pymodbus import (  # noqa: E402
    RegisterServer,
    REGISTERS,
    Sun2000,
    ModbusDataCollector2000Delux,
)
from check_venus_controller import HUB, LOADS, VerifiedSite, controller  # noqa: E402
from simulate_dbus_power_limit import (  # noqa: E402
    BUS_ITEM,
    LIMIT,
    SERVICE,
    drain_private_bus,
    private_bus,
)
from private_dbus import unexport_service  # noqa: E402
from ve_utils import unwrap_dbus_value  # noqa: E402
from vedbus import VeDbusService  # noqa: E402
from dbus_huaweisun2000_pvinverter.main import (  # noqa: E402
    DbusSun2000Service,
    _build_dbus_paths,
)
from dbus_huaweisun2000_pvinverter.device_worker import DeviceWorker  # noqa: E402
from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter  # noqa: E402
from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy  # noqa: E402
from dbus_huaweisun2000_pvinverter.lifecycle import Lifecycle  # noqa: E402
from dbus_huaweisun2000_pvinverter.settings import HuaweiSUN2000Settings  # noqa: E402


def wait_until(check, seconds=6):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Condition not met at line {check.__code__.co_firstlineno}"
            )
        time.sleep(0.05)


class DelayedDongle(RegisterServer):
    def setup(self):
        self.server.clients.append(self.client_address)

    def receive(self, count):
        # Allow the scheduled 5 s backoff even on a slow CI runner.
        self.request.settimeout(30)
        data = super().receive(count)
        if data and self.server.pause.is_set():
            self.server.blocked.set()
            if not self.server.release.wait(25):
                raise TimeoutError("test did not release the FC03 response")
        return data


@contextmanager
def dongle(host):
    assert host in ("127.0.0.1", "127.0.0.2")
    with socketserver.ThreadingTCPServer((host, 0), DelayedDongle) as server:
        server.functions = []
        server.clients = []
        server.pause, server.blocked, server.release = Event(), Event(), Event()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.release.set()
            server.shutdown()
            thread.join(3)
    assert set(server.functions) == {3}, server.functions
    assert len(server.clients) == 1, server.clients


@contextmanager
def running(run):
    errors = []

    def execute():
        try:
            run.run()
        except Exception as exc:
            errors.append(exc)

    thread = Thread(target=execute, daemon=True)
    thread.start()
    try:
        yield
    finally:
        run.post(run.request_stop)
        thread.join(3)
        assert not thread.is_alive()
        if errors:
            raise errors[0]


class MonitoringSite(VerifiedSite):
    """Record only senders that really request the monitored PV data."""

    def service(self, name, data):
        if name == "settings":
            data["/Settings/System/TimeZone"] = "UTC"
        return super().service(name, data)

    def observe(self, connection, message):
        if message.get_member() in ("GetItems", "GetValue", "GetText"):
            self.readers.add(message.get_sender())
        return super().observe(connection, message)


def device(server):
    host, port = server.server_address
    inv = Sun2000(host=host, port=port, modbus_unit=7, timeout=22, retries=1, wait=0)
    return ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)


class MonitoringSettings(HuaweiSUN2000Settings):
    """Use the real asynchronous timezone reader on the private settings bus."""

    def __init__(self, panel):
        self.dbus_conn = panel
        self.settings = dict(
            vrm_instance="pvinverter:1",
            smart_meter=2,
            position=2,
            custom_name="Lab",
            update_time_ms=250,
            shadow_mode=1,
            power_probe=0,
        )

    def get_indicator_instance(self):
        return 101

    def watch_gui_language(self, on_change):
        return "en"


def monitoring(stack, settings, bus, dev, worker, run, writer, energy):
    first = True

    def post(cb):
        nonlocal first
        if first:
            first = False
            return  # Drop exactly one completed operation.
        run.post(cb)

    def export(name, bus=bus, **kwargs):
        instance = VeDbusService(name, bus=bus, **kwargs)
        stack.callback(unexport_service, instance)
        return instance

    return DbusSun2000Service(
        SERVICE,
        settings,
        _build_dbus_paths(),
        dev,
        phase_type="Three-phase",
        service_factory=export,
        timeout_add=run.timer,
        post=post,
        read_executor=worker,
        writer=writer,
        energy=energy,
    )


@contextmanager
def lab(server, path):
    with ExitStack() as stack:
        address = stack.enter_context(private_bus())
        stack.callback(drain_private_bus)

        def connection():
            bus = dbus.bus.BusConnection(address)
            stack.callback(bus.close)
            return bus

        server_bus, client, panel = connection(), connection(), connection()
        site = MonitoringSite(1, 2, LOADS)
        site.readers = set()
        stack.callback(site.close)
        site.register(address, client, server_bus)
        run = stack.enter_context(Lifecycle())
        writer = stack.enter_context(HistoryWriter())
        dev = device(server)
        worker = stack.enter_context(DeviceWorker(dev.invSun2000.disconnect))
        settings = MonitoringSettings(panel)
        run.begin_startup()
        zone = run.wait_for(settings.request_timezone(), "GX time zone", timeout=3)
        assert str(zone) == "UTC"
        history = worker.submit(
            lambda: MeterEnergy(path, source=f"lab/7/{zone}", zone=zone, writer=writer)
        )
        energy = run.wait_for(history, "history restore")
        service = monitoring(
            stack, settings, server_bus, dev, worker, run, writer, energy
        )
        if service.diagnostics.reader is not None:
            stack.callback(service.diagnostics.reader.close)
        stack.callback(server.release.set)
        stack.enter_context(running(run))

        def read(path):
            obj = client.get_object(SERVICE, path, introspect=False)
            return unwrap_dbus_value(dbus.Interface(obj, BUS_ITEM).GetValue(timeout=2))

        wait_until(lambda: read("/Ac/Power") == 5800)
        wait_until(lambda: read("/Diagnostics/SmartMeter/Power") == -500)
        assert read("/Diagnostics/Poll/WatchdogCompletions") >= 1
        assert read("/Diagnostics/Poll/LastRecoveredStage") in ("pv", "meter")
        assert LIMIT.lstrip("/") not in read("/")
        assert writer.flush(2)
        yield site, service, read, writer


def invalid_generation(server, read):
    """Real FC03 and GLib. Publication recovers without reconnecting."""
    for high, low in ((0x7FFF, 0xFFFF), (0x8000, 0)):
        server.registers = {**REGISTERS, 32080: high, 32081: low}
        wait_until(lambda: read("/Ac/Power") is None)
        assert read("/Diagnostics/InvalidSampleCount") >= 1
        assert read("/Connected") == 1
        assert read("/Diagnostics/FailureCount") == 0
        assert read("/Diagnostics/Shadow/Total/Limit") is None
        server.registers = REGISTERS
        wait_until(lambda: read("/Ac/Power") == 5800)


def combined_outage(server, service, read):
    original = service._cycle.publisher.publish_offline
    attempts = []
    assert read("/Ac/L1/Voltage") == 230
    energy = read("/Ac/Energy/Forward")
    assert energy == 4.6

    def publish(*args):
        attempts.append(time.monotonic())
        if len(attempts) == 1:
            raise dbus.DBusException("injected offline publication failure")
        original(*args)

    service._cycle.publisher.publish_offline = publish
    server.pause.set()
    assert server.blocked.wait(3)
    wait_until(lambda: read("/Connected") == 0, 17)
    assert read("/Ac/Power") is None
    for path in ("/Ac/L1/Voltage", "/Ac/L1/Current", "/Ac/L1/Frequency", "/Latency"):
        assert read(path) is None
    assert read("/Ac/Energy/Forward") == energy
    assert read("/Diagnostics/SmartMeter/Power") is None
    assert len(attempts) == 2 and not server.release.is_set()
    server.release.set()
    wait_until(lambda: read("/Connected") == 1 and read("/Ac/Power") == 5800, 9)
    assert read("/Ac/L1/Voltage") == 230
    assert read("/Diagnostics/FailureCount") == 1
    assert LIMIT.lstrip("/") not in read("/")


def attach_controller(stack, site):
    proc = stack.enter_context(controller(site.address))
    site.process = proc
    wait_until(lambda: site.client.name_has_owner(HUB))
    owner = site.client.get_name_owner(HUB)
    assert site.controller_sender(owner, owner)
    wait_until(lambda: site.status()["Ess/EnergyMeterInUse"] == 1)
    wait_until(
        lambda: any(site.controller_sender(owner, s) for s in site.readers.copy())
    )
    return proc


def exercise(path, with_controller):
    with (
        dongle("127.0.0.1") as server,
        lab(server, path) as (site, service, read, writer),
    ):
        with ExitStack() as stack:
            proc = attach_controller(stack, site) if with_controller else None
            if not proc:
                invalid_generation(server, read)
            combined_outage(server, service, read)
            if proc:
                assert proc.poll() is None and not site.calls
        if proc:
            wait_until(lambda: not site.client.name_has_owner(HUB))
            assert not site.calls and read("/Ac/Power") == 5800
        assert writer.flush(2) and path.exists()
    path.write_bytes(b'{"broken":')
    with (
        dongle("127.0.0.2") as replacement,
        lab(replacement, path) as (_, _, read, writer),
    ):
        assert read("/Diagnostics/Storage/BackupRecoveries") == 1
        assert (
            writer.flush(2)
            and path.read_bytes() == path.with_suffix(".json.bak").read_bytes()
        )
        replacement.pause.set()
        assert replacement.blocked.wait(3)
    print(
        json.dumps(
            dict(
                requests=len(server.functions) + len(replacement.functions),
                function_codes=sorted(set(server.functions + replacement.functions)),
                connections_per_start=[len(server.clients), len(replacement.clients)],
                controller=with_controller,
                recovered=True,
                restart=True,
                restored_history=True,
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--controller", action="store_true")
    args = parser.parse_args()
    if not __debug__ or not Path("/.dockerenv").exists():
        raise RuntimeError("Run with assertions in the isolated Venus container")
    with TemporaryDirectory() as tmp:
        exercise(Path(tmp) / "meter.json", args.controller)
