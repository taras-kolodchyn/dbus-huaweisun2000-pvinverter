"""Exercise real BusItem calls on a new private bus in the Venus Docker image."""

from pathlib import Path
import subprocess
import sys
import threading

import dbus
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

sys.path.insert(0, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from ve_utils import unwrap_dbus_value  # noqa: E402
from vedbus import VeDbusItemExport, VeDbusService  # noqa: E402
from simulate_venus_ess import VenusPlanner  # noqa: E402

BUS_ITEM = "com.victronenergy.BusItem"
SERVICE = "com.victronenergy.pvinverter.simulation"
LIMIT = "/Ac/PowerLimit"


def check(address):
    # Never use an inherited session address or the system bus.
    server = dbus.bus.BusConnection(address)
    client = dbus.bus.BusConnection(address)
    planner = VenusPlanner(30000, 30000)

    class LimitItem(VeDbusItemExport):
        # The normal change callback skips identical writes and echoes new
        # values immediately. Here only simulated readback updates GetValue.
        @dbus.service.method(BUS_ITEM, in_signature="v", out_signature="i")
        def SetValue(self, value):
            return 0 if planner.request(unwrap_dbus_value(value)) else 2

    service = VeDbusService(SERVICE, bus=server, register=False)
    service.add_path("/Ac/MaxPower", 30000)
    service.add_path("/Ac/Power", 12000)
    service.add_path(LIMIT, None, writeable=True, itemtype=LimitItem)
    service.register()

    def item(path):
        return dbus.Interface(client.get_object(SERVICE, path), BUS_ITEM)

    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    worker.start()
    try:
        limit = item(LIMIT)
        assert item("/Ac/MaxPower").GetValue() == 30000
        assert item("/Ac/Power").SetValue(9000) != 0
        assert limit.SetValue(9000) != 0  # No initial feedback yet.
        planner.tick(0, 30000)
        service[LIMIT] = 30000
        for invalid in (-1, 30001, True, "9000", float("nan")):
            assert limit.SetValue(invalid) != 0
        assert limit.SetValue(dbus.Double(9000)) == 0
        assert limit.GetValue() == 30000
        assert planner.tick(0, 30000).command_watts == 9000
        service[LIMIT] = 9000
        assert limit.GetValue() == 9000
        assert item("/Ac/Power").GetValue() == 12000
        for second in range(1, 65):
            if second == 5:
                assert limit.SetValue(9000) == 0  # Identical to GetValue.
            assert planner.tick(second, 9000).target_watts == 9000
        assert planner.tick(65, 9000).command_watts == 30000
        planner.tick(66, None)
        service[LIMIT] = None
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert limit.SetValue(0) != 0
    finally:
        loop.quit()
        worker.join(timeout=2)
        client.close()
        server.close()


def main():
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
            check(address)
        finally:
            daemon.terminate()


if __name__ == "__main__":
    main()
