"""Exercise real BusItem calls on a new private bus in the Venus Docker image."""

import csv
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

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

        # A lost release must not block a second press. A late release
        # must not switch the view back after another button was pressed.
        today = item("/SwitchableOutput/output_2/State")
        yesterday = item("/SwitchableOutput/output_3/State")
        assert yesterday.SetValue(1) == 0 and yesterday.GetValue() == 1
        assert selected.GetValue() == 1
        assert today.SetValue(1) == 0 and selected.GetValue() == 0
        assert yesterday.GetValue() == 0
        assert yesterday.SetValue(0) == 0 and selected.GetValue() == 0
        assert today.SetValue(0) == 0 and today.GetValue() == 0
        for invalid in (True, False, -1, 2, 0.5, "1"):
            assert yesterday.SetValue(invalid) != 0
        assert selected.GetValue() == 0

        # VRM may retry a selection that the GX already applied. Even an
        # identical write needs a coherent reply, including unchanged rows.
        replies = []
        received = threading.Event()
        dim = SELECTOR + "Dimming"

        def on_items(items):
            if dim in items:
                replies.append(items)
                received.set()

        client.add_signal_receiver(
            on_items, "ItemsChanged", BUS_ITEM, bus_name=SERVICE_NAME, path="/"
        )
        for period in (0, 1):
            if period:
                received.clear()
                assert selected.SetValue(period) == 0
                assert received.wait(2)
            received.clear()
            assert selected.SetValue(dbus.Double(period)) == 0
            assert received.wait(2), "No panel snapshot for repeated selection"
            response = replies[-1]
            assert response[dim]["Value"] == period
            root = "/GenericInput/11/"
            assert response[root + "Settings/ShowUIInput"]["Value"] == (
                0 if period else 4
            )
            assert response[root + "Value"]["Value"] == (0 if period else -250)
            assert response[root + "Status"]["Value"] == period
            assert response["/GenericInput/5/Settings/PrimaryLabel"]["Value"] == (
                "Учора" if period else "Сьогодні"
            )
            assert "/GenericInput/18/Value" in response
            assert "/GenericInput/1/Value" not in response
            assert "/Mgmt/Connection" not in response
            for invalid in (bool(period), -1, 6, 0.5, "0"):
                assert selected.SetValue(invalid) != 0
            assert selected.GetValue() == period
        assert len(replies) == 3
        for _ in range(2):
            received.clear()
            assert yesterday.SetValue(1) == 0
            assert received.wait(2)
            assert replies[-1][dim]["Value"] == 1
            name = "/SwitchableOutput/output_3/Settings/CustomName"
            assert replies[-1][name]["Value"] == "2. Учора ●"
            assert replies[-1]["/GenericInput/11/Settings/ShowUIInput"]["Value"] == 0
        assert yesterday.SetValue(0) == 0

        # A dashboard that missed Today -> Yesterday still shows live
        # watts. Yesterday -> All time must hide them even though the GX
        # already has ShowUIInput=0 and would normally send no delta.
        updates = []
        refreshed = threading.Event()

        def on_selection(items):
            label = items.get("/GenericInput/5/Settings/PrimaryLabel", {})
            if label.get("Value") == "За весь час":
                updates.append(items)
                refreshed.set()

        client.add_signal_receiver(
            on_selection, "ItemsChanged", BUS_ITEM, bus_name=SERVICE_NAME, path="/"
        )
        assert selected.SetValue(5) == 0
        assert refreshed.wait(2)
        for index in (7, 11, 12, 13, 14):
            path = f"/GenericInput/{index}/Settings/ShowUIInput"
            assert path in updates[0] and updates[0][path]["Value"] == 0
    finally:
        loop.quit()
        worker.join(timeout=2)
        for bus in (client, panel, gx):
            bus.close()


def check_slow_reads(address):
    """A blocked Modbus read must not block the display on the GLib loop."""
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths
    from dbus_huaweisun2000_pvinverter.meter_indicators import SELECTOR, SERVICE_NAME

    server, panel, client = (dbus.bus.BusConnection(address) for _ in range(3))
    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    pv_started, pv_release, meter_started, meter_release = (
        threading.Event() for _ in range(4)
    )
    reads = []
    timers = []
    finished = threading.Event()
    failures = iter((False, True, False))

    def pv():
        reads.append(("pv", threading.get_ident()))
        pv_started.set()
        assert pv_release.wait(5)
        if next(failures):
            raise TimeoutError("Simulated PV timeout")
        return {"/Ac/Power": 1234}

    def meter(*args, **kwargs):
        reads.append(("meter", threading.get_ident()))
        meter_started.set()
        assert meter_release.wait(5)
        payload = bytearray(78)
        payload[1] = payload[51] = payload[77] = 1
        payload[26:30] = (350).to_bytes(4, "big")
        return bytes(payload)

    def schedule(ms, callback):
        timers.append((ms, callback, threading.get_ident()))
        if len(timers) > 1:
            finished.set()

    def service(name, bus=server, **kw):
        return VeDbusService(name, bus=bus, **kw)

    values = dict(smart_meter=2, position=2, update_time_ms=1000, custom_name="PV")
    settings = SimpleNamespace(
        get=values.get,
        dbus_conn=panel,
        get_vrm_instance=lambda: 1,
        get_indicator_instance=lambda: 101,
        get_meter_timezone=lambda: None,
        watch_gui_language=lambda callback: "uk",
    )
    with (
        ThreadPoolExecutor(max_workers=1) as reads_pool,
        TemporaryDirectory() as tmp,
        patch(
            "dbus_huaweisun2000_pvinverter.main.STATE_FILE", Path(tmp) / "meter.json"
        ),
    ):
        DbusSun2000Service(
            SERVICE,
            settings,
            _build_dbus_paths(),
            SimpleNamespace(getData=pv, invSun2000=SimpleNamespace(read_range=meter)),
            service_factory=service,
            timeout_add=schedule,
            read_executor=reads_pool,
        )
        worker.start()
        try:

            def item(path, name=SERVICE_NAME):
                return dbus.Interface(client.get_object(name, path), BUS_ITEM)

            selected = item(SELECTOR + "Dimming")
            assert selected.GetValue() == 0
            GLib.idle_add(timers[0][1])
            assert pv_started.wait(2)
            assert selected.SetValue(1, timeout=1) == 0
            assert selected.GetValue(timeout=1) == 1
            pv_release.set()
            assert meter_started.wait(2)
            assert item("/Ac/Power", SERVICE).GetValue(timeout=1) == 1234
            assert len(timers) == 1
            assert selected.SetValue(0, timeout=1) == 0
            assert selected.GetValue(timeout=1) == 0
            state = Path(tmp) / "meter.json"
            before = state.stat()
            assert selected.SetValue(0, timeout=1) == 0
            assert state.stat().st_ino == before.st_ino
            assert state.stat().st_mtime_ns == before.st_mtime_ns
            meter_release.set()
            assert finished.wait(2)
            assert item("/GenericInput/11/Value").GetValue() == -350
            assert [op for op, _ in reads] == ["pv", "meter"]
            assert reads[0][1] == reads[1][1] != worker.ident
            assert len(timers) == 2 and timers[1][2] == worker.ident
            assert 100 <= timers[1][0] <= 1000

            # An exception in the worker must still apply the offline
            # backoff, skip the meter read and leave the next timer armed.
            visible = item("/GenericInput/11/Settings/ShowUIInput")
            connected = item("/Connected", SERVICE)
            finished.clear()
            GLib.idle_add(timers[-1][1])
            assert finished.wait(2)
            assert len(timers) == 3 and timers[-1][0] > 1000
            assert connected.GetValue() == 0 and visible.GetValue() == 0
            assert selected.SetValue(1) == 0
            finished.clear()
            GLib.idle_add(timers[-1][1])
            assert finished.wait(2)
            assert len(timers) == 4 and timers[-1][0] <= 1000
            assert connected.GetValue() == 1 and visible.GetValue() == 0
            assert selected.GetValue() == 1
            assert selected.SetValue(0) == 0
            assert visible.GetValue() == 4
            assert [op for op, _ in reads] == ["pv", "meter", "pv", "pv", "meter"]
            assert len({tid for _, tid in reads}) == 1
        finally:
            pv_release.set()
            meter_release.set()
            loop.quit()
            worker.join(timeout=3)
            for bus in (client, panel, server):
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
            check_slow_reads(address)
        finally:
            daemon.terminate()


if __name__ == "__main__":
    main()
