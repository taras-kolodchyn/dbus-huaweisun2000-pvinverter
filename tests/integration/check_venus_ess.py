"""Exercise real BusItem calls on a new private bus in the Venus Docker image."""

import csv
import io
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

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


def check_shadow(address):
    """Run the real driver service against a read-only in-memory meter."""
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths
    from capture_shadow import samples
    from replay_shadow import replay

    server = dbus.bus.BusConnection(address)
    client = dbus.bus.BusConnection(address)
    name = "com.victronenergy.pvinverter.shadowtest"
    payload = bytearray(78)
    payload[1] = payload[51] = payload[77] = 1
    payload[64:68] = (1000).to_bytes(4, "big")
    payload[72:76] = (-1000).to_bytes(4, "big", signed=True)
    reads = []

    def read(start, quantity, **kwargs):
        reads.append((start, quantity))
        return bytes(payload)

    settings = dict(
        shadow_mode=1, smart_meter=1, position=2, update_time_ms=1000, custom_name="PV"
    )
    pv = {
        "/Ac/Power": 12000.0,
        "/Ac/NumberOfPhases": 3,
        "/Ac/MaxPower": 30000.0,
        "/Diagnostics/DeviceStatus": 512,
    }
    connector = SimpleNamespace(
        invSun2000=SimpleNamespace(read_range=read), getData=lambda: pv
    )
    driver = DbusSun2000Service(
        name,
        SimpleNamespace(get=settings.get, get_vrm_instance=lambda: 1),
        _build_dbus_paths(),
        connector,
        service_factory=lambda name, **kw: VeDbusService(name, bus=server, **kw),
        timeout_add=lambda *_: None,
    )
    driver._update()
    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    worker.start()
    try:

        def item(path):
            return dbus.Interface(client.get_object(name, path), BUS_ITEM)

        paths = item("/").GetValue()
        assert "Ac/PowerLimit" not in paths and LIMIT not in paths
        assert item("/Ac/Power").GetValue() == 12000
        assert item("/Diagnostics/Shadow/Total/Limit").GetValue() == 12000
        limit = item("/Diagnostics/Shadow/PerPhase/Limit")
        assert limit.GetValue() == 9000
        assert limit.SetValue(7000) != 0
        assert limit.GetValue() == 9000
        diagnostics = item("/Diagnostics/Shadow")
        rows = io.StringIO()
        csv.writer(rows).writerows(samples(diagnostics.GetValue, 1))
        rows.seek(0)
        (replayed,) = replay(rows)
        assert replayed["State"] == "active"
        assert replayed["PerPhase/Limit"] == limit.GetValue()
        assert replayed["PerPhase/RampSlowSeconds"] == 20
        assert replayed["DeviceStatus"] == 512
        assert 0 <= time.time() - replayed["LastUpdateTimestamp"] <= 12
        connector.getData = lambda: None
        driver._update()
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert reads == [(37100, 39)]
    finally:
        loop.quit()
        worker.join(timeout=2)
        client.close()
        server.close()


def check_meter_language(address):
    """Exercise both Venus language signals on the private test bus."""
    from dbus_huaweisun2000_pvinverter.meter_indicators import (
        MeterIndicators,
        SELECTOR,
        SERVICE_NAME,
    )
    from dbus_huaweisun2000_pvinverter.settings import HuaweiSUN2000Settings
    from dbus_huaweisun2000_pvinverter.smart_meter import empty_snapshot

    gx, panel, client = (dbus.bus.BusConnection(address) for _ in range(3))
    path = "/Settings/Gui/Language"
    local = VeDbusService("com.victronenergy.settings", bus=gx, register=False)
    local.add_path(path, "uk", writeable=False)
    local.register()
    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    worker.start()
    try:
        changed = threading.Event()

        def switch(code):
            indicators.set_language(code)
            changed.set()

        def item(key):
            return dbus.Interface(client.get_object(SERVICE_NAME, key), BUS_ITEM)

        # Bypass LocalSettings registration and use only the isolated bus.
        settings = HuaweiSUN2000Settings.__new__(HuaweiSUN2000Settings)
        settings.dbus_conn = panel
        language = settings.watch_gui_language(switch)
        display = VeDbusService(SERVICE_NAME, bus=panel, register=False)
        indicators = MeterIndicators(display, 101, language=language)
        sample = empty_snapshot("online")
        sample.update(Power=250, Frequency=50, LastUpdateTimestamp=time.time())
        indicators.publish(sample)
        periods = item(SELECTOR + "Settings/Labels")
        selected = item(SELECTOR + "Dimming")
        remote = item("/GenericInput/11/Settings/PrimaryLabel")
        assert periods.GetValue()[0] == "Сьогодні"
        assert remote.GetValue() == "✳️ Експорт"
        assert selected.SetValue(1) == 0
        local[path] = "en"
        assert changed.wait(2) and periods.GetValue()[1] == "Yesterday"
        assert selected.GetValue() == 1
        assert item("/GenericInput/11/Settings/ShowUIInput").GetValue() == 0
        changed.clear()
        with local as paths:
            paths[path] = "uk"
        assert changed.wait(2) and periods.GetValue()[1] == "Учора"
        assert selected.GetValue() == 1
        assert selected.SetValue(0) == 0
        assert remote.GetValue() == "✳️ Експорт"
        assert item("/GenericInput/1/Value").GetValue() == -250
    finally:
        loop.quit()
        worker.join(timeout=2)
        for bus in (client, panel, gx):
            bus.close()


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
            check_shadow(address)
            check_meter_language(address)
        finally:
            daemon.terminate()


if __name__ == "__main__":
    main()
