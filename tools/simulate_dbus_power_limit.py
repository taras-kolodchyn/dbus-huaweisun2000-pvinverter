"""Exercise Venus /Ac/PowerLimit on a disposable private bus with synthetic PV."""

import argparse
from concurrent.futures import Future
from contextlib import contextmanager
import csv
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

from simulate_venus_ess import ESS_TIMEOUT, SimulatedInverter, Supervisor  # noqa: E402

SERVICE = "com.victronenergy.pvinverter.simulation"
BUS_ITEM = "com.victronenergy.BusItem"
LIMIT = "/Ac/PowerLimit"
DIAG = "/Diagnostics/PowerLimit/"
RATING = 30000
PHASE_POWERS = ("/Ac/L1/Power", "/Ac/L2/Power", "/Ac/L3/Power")


class PowerLimitModel:
    """A request received before tick N belongs to simulated second N."""

    def __init__(
        self, *, ceiling=RATING, available=12000, gradient=0.5, retained_limit=False
    ):
        self.supervisor = Supervisor("synthetic-sun2000", RATING, ceiling, 3)
        self.inverter = SimulatedInverter(
            RATING, ceiling, available, gradient, retained_limit=retained_limit
        )
        self.second = -1
        self.pv = None
        self.paths = {
            LIMIT: None,
            DIAG + "State": "waiting",
            DIAG + "RequestWatts": None,
            DIAG + "TargetWatts": None,
            DIAG + "CommandWatts": None,
            DIAG + "ReadbackWatts": None,
        }

    def request(self, watts):
        # The offline supervisor starts seeded with the assumed ceiling. Wait
        # for the first sample, and never queue work while recovery owns it.
        planner = self.supervisor.planner
        return self.second >= 0 and planner is not None and planner.request(watts)

    def step(self, *, online=True, refuse=False):
        self.second += 1
        observed = self.inverter.observe(self.second)
        readback = observed if online else None
        planner = self.supervisor.planner
        request = planner.pending if planner is not None else None
        plan = self.supervisor.tick(self.second, None, readback)
        planner = self.supervisor.planner
        ready = planner is not None and planner.online and not planner.blocked
        self.paths[LIMIT] = readback if ready else None
        self.paths[DIAG + "State"] = plan.state
        self.paths[DIAG + "RequestWatts"] = request
        self.paths[DIAG + "TargetWatts"] = plan.target_watts
        self.paths[DIAG + "CommandWatts"] = plan.command_watts
        self.paths[DIAG + "ReadbackWatts"] = readback
        self.pv = None
        if online:
            power = self.inverter.power
            self.pv = {
                "/Ac/Power": power,
                "/Ac/MaxPower": RATING,
                "/Ac/NumberOfPhases": 3,
                "/Diagnostics/DeviceStatus": 512,
                "/StatusCode": 7,
                **dict.fromkeys(PHASE_POWERS, power / 3),
            }
        self.inverter.advance(self.second, None if refuse else plan.command_watts)


@contextmanager
def private_bus():
    """Start our own daemon. Never take an address from the caller or environment."""
    from dbus.mainloop.glib import DBusGMainLoop

    DBusGMainLoop(set_as_default=True)
    with subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    ) as daemon:
        try:
            address = daemon.stdout.readline().strip()
            if not address.startswith("unix:"):
                raise RuntimeError("Expected a private Unix D-Bus address")
            yield address
        finally:
            daemon.terminate()


@contextmanager
def power_limit_lab(**options):
    """Run the driver's PV service and an independent client on a private bus."""
    import dbus
    from gi.repository import GLib
    from ve_utils import unwrap_dbus_value
    from vedbus import VeDbusItemExport, VeDbusService
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths

    model = PowerLimitModel(**options)

    class LimitItem(VeDbusItemExport):
        # The standard setter skips equal writes and echoes new ones immediately.
        @dbus.service.method(BUS_ITEM, in_signature="v", out_signature="i")
        def SetValue(self, value):
            return 0 if model.request(unwrap_dbus_value(value)) else 2

    class SimulationService(VeDbusService):
        def add_path(self, path, value, **kwargs):
            kwargs["writeable"] = path == LIMIT
            if path == LIMIT:
                kwargs["itemtype"] = LimitItem
                kwargs["gettextcallback"] = lambda _, w: (
                    "---" if w is None else f"{w} W"
                )
            elif path == "/Mgmt/Connection":
                value = "Simulation only"
            elif path == "/Connected":
                value = 0
            elif path == "/Ac/MaxPower":
                value = RATING
            elif path == "/Ac/Power" or path in PHASE_POWERS:
                value = None
            return super().add_path(path, value, **kwargs)

    def factory(name, *, register):
        service = SimulationService(name, bus=server, register=register)
        for path, value in model.paths.items():
            service.add_path(path, value)
        return service

    def item(path):
        return dbus.Interface(client.get_object(SERVICE, path), BUS_ITEM)

    def step(**kwargs):
        # Serialize each virtual tick with SetValue on the GLib thread.
        done = Future()

        def poll():
            try:
                model.step(**kwargs)
                driver._update()
                with driver._dbusservice as service:
                    for path, value in model.paths.items():
                        service[path] = value
                    if model.pv is None:
                        for path in ("/Ac/Power", *PHASE_POWERS):
                            service[path] = None
                done.set_result(None)
            except Exception as exc:
                done.set_exception(exc)
            return False

        GLib.idle_add(poll)
        done.result(timeout=5)

    settings = dict(
        smart_meter=0,
        shadow_mode=0,
        position=1,
        update_time_ms=1000,
        custom_name="SUN2000 simulation",
    )
    with private_bus() as address:
        server = dbus.bus.BusConnection(address)
        client = dbus.bus.BusConnection(address)
        loop = GLib.MainLoop()
        worker = threading.Thread(target=loop.run, daemon=True)
        try:
            driver = DbusSun2000Service(
                SERVICE,
                SimpleNamespace(get=settings.get, get_vrm_instance=lambda: 1),
                _build_dbus_paths(),
                SimpleNamespace(getData=lambda: model.pv),
                service_factory=factory,
                timeout_add=lambda *_: None,
            )
            worker.start()
            yield item, step
        finally:
            loop.quit()
            if worker.is_alive():
                worker.join(timeout=2)
            client.close()
            server.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ceiling-watts", type=int, default=RATING)
    parser.add_argument("--available-watts", type=int, default=12000)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    parser.add_argument(
        "--retained-limit",
        action="store_true",
        help="Keep the cap until the model receives an explicit release",
    )
    parser.add_argument(
        "--request",
        type=int,
        action="append",
        nargs=2,
        metavar=("SECOND", "WATTS"),
        help="Repeat for each ESS call, starting at second 1",
    )
    args = parser.parse_args()
    calls = dict(args.request or [(1, 9000), (6, 9000)])
    if args.request and len(calls) != len(args.request):
        parser.error("Specify at most one request per second")
    if any(t < 1 or not 0 <= w <= RATING for t, w in calls.items()):
        parser.error("Expected positive seconds and 0–30000 watts")
    if not all(0 <= w <= RATING for w in (args.ceiling_watts, args.available_watts)):
        parser.error("Ceiling and available power must be within 0–30000 watts")

    from ve_utils import unwrap_dbus_value

    with power_limit_lab(
        ceiling=args.ceiling_watts,
        available=args.available_watts,
        gradient=args.gradient,
        retained_limit=args.retained_limit,
    ) as (item, step):
        limit = item(LIMIT)
        fields = {
            "request_watts": item(DIAG + "RequestWatts"),
            "target_watts": item(DIAG + "TargetWatts"),
            "command_watts": item(DIAG + "CommandWatts"),
            "limit_watts": limit,
            "power_watts": item("/Ac/Power"),
            "state": item(DIAG + "State"),
        }
        writer = csv.writer(sys.stdout)
        writer.writerow(["second", *fields])
        for second in range(max(calls) + ESS_TIMEOUT + 2):
            if second in calls and limit.SetValue(calls[second]) != 0:
                raise RuntimeError(f"Rejected ESS request at {second}s")
            step()
            values = [unwrap_dbus_value(p.GetValue()) for p in fields.values()]
            writer.writerow([second, *values])


if __name__ == "__main__":
    main()
