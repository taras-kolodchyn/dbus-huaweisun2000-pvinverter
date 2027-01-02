"""Exercise real BusItem calls on a new private bus in the Venus Docker image."""

import csv
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sys
import threading
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import dbus
from gi.repository import GLib

sys.path.insert(0, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from ve_utils import unwrap_dbus_value  # noqa: E402
from vedbus import VeDbusService  # noqa: E402
from simulate_dbus_power_limit import (  # noqa: E402
    BUS_ITEM,
    DIAG,
    LIMIT,
    SERVICE,
    power_limit_lab,
    private_bus,
    stop_private_loop,
)


def check_power_limit():
    with power_limit_lab() as (item, step):
        limit = item(LIMIT)
        power = item("/Ac/Power")
        state = item(DIAG + "State")
        target = item(DIAG + "TargetWatts")
        assert item("/Connected").GetValue() == 0
        assert item("/Ac/MaxPower").GetValue() == 30000
        assert unwrap_dbus_value(power.GetValue()) is None
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert limit.SetValue(9000) != 0
        step()  # First sample at second 0.
        assert item("/Connected").GetValue() == 1
        assert item("/Ac/StatusCode").GetValue() == item("/StatusCode").GetValue() == 7
        assert item("/Ac/MaxPower").GetValue() == 30000
        assert item("/Ac/NumberOfPhases").GetValue() == 3
        assert item("/Ac/L1/Power").GetValue() == 4000
        assert item("/Mgmt/Connection").GetValue() == "Simulation only"
        for path in ("/Ac/Power", "/Ac/MaxPower", "/Connected", DIAG + "TargetWatts"):
            assert item(path).SetValue(9000) != 0
        for bad in (
            -1,
            30001,
            True,
            "9000",
            float("nan"),
            float("inf"),
            dbus.Array([], signature="i"),
        ):
            assert limit.SetValue(bad) == 2
        confirmed = threading.Event()

        def on_change(changes):
            if LIMIT in changes and changes[LIMIT]["Value"] == 9000:
                confirmed.set()

        subscription = item("/").connect_to_signal("ItemsChanged", on_change)
        assert limit.SetValue(dbus.Double(9000)) == 0
        assert limit.GetValue() == 30000
        step()
        assert target.GetValue() == 9000
        assert limit.GetValue() == 30000 and power.GetValue() == 12000
        assert not confirmed.is_set()
        step()
        assert confirmed.wait(2)
        subscription.remove()
        assert limit.GetValue() == 9000 and power.GetValue() == 11850
        assert limit.GetText() == "9000 W"
        for second in range(3, 63):
            if second == 6:
                assert limit.SetValue(9000) == 0  # Same value renews the request.
            if second == 62:
                assert limit.SetValue(-1) == 2  # Rejection must not renew it.
            step()
        assert limit.GetValue() == 9000 and power.GetValue() == 9000
        step()
        assert state.GetValue() == "fallback"
        assert item(DIAG + "DeadlineSecond").GetValue() == 66
        assert item(DIAG + "FallbackState").GetValue() == "pending"
        assert limit.GetValue() == 9000 and power.GetValue() == 9000
        step()
        assert item(DIAG + "ConfirmedSecond").GetValue() == 64
        assert item(DIAG + "FallbackState").GetValue() == "on-time"
        assert limit.GetValue() == 30000 and power.GetValue() == 9150
        assert limit.SetValue(0) == 0
        step()
        step()
        assert limit.GetValue() == 0
        step(online=False)
        assert item("/Connected").GetValue() == 0
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert unwrap_dbus_value(power.GetValue()) is None
        assert limit.SetValue(0) == 2
        step()
        assert state.GetValue() == "checking"
        assert limit.SetValue(8000) == 2
        for _ in range(4):
            step()
        assert state.GetValue() == "idle"
        assert limit.GetValue() == 30000
        assert unwrap_dbus_value(target.GetValue()) is None

    with power_limit_lab(ceiling=11000) as (item, step):
        limit = item(LIMIT)
        step()
        assert limit.SetValue(15000) == 0
        step()
        assert item(DIAG + "TargetWatts").GetValue() == limit.GetValue() == 11000
        assert limit.SetValue(7000) == 0
        for _ in range(4):
            step(refuse=True)
        assert item(DIAG + "State").GetValue() == "unconfirmed"
        assert item(DIAG + "ReadbackWatts").GetValue() == 11000
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert limit.SetValue(9000) == 2


def check_dongle():
    """Exercise D-Bus → FC16 → FC03 → D-Bus, including an ambiguous reply."""
    with power_limit_lab(
        modbus=True,
        ceiling=11000,
        device_ttl=90,
        readback_delay=3,
        retained_limit=True,
    ) as (item, step):
        limit = item(LIMIT)
        step()
        assert item(DIAG + "Transport").GetValue() == "loopback"
        assert limit.SetValue(9000) == 0
        step(lost_ack=True)
        assert item(DIAG + "Result").GetValue() == "lost-ack"
        for _ in range(2):
            step()
            assert limit.GetValue() == 11000
        step()
        assert limit.GetValue() == 9000
        assert item("/Ac/Power").GetValue() == 10550
        assert item(DIAG + "CommandCount").GetValue() == 1
        for _ in range(54):
            step()
        assert item(DIAG + "Result").GetValue() == "ack"
        assert item(DIAG + "CommandWatts").GetValue() == 11000
        assert item(DIAG + "FallbackState").GetValue() == "pending"
        assert limit.GetValue() == 9000
        for _ in range(3):
            step()
        assert item(DIAG + "ConfirmedSecond").GetValue() == 61
        assert item(DIAG + "FallbackState").GetValue() == "on-time"
        assert limit.GetValue() == 11000
        assert item(DIAG + "CommandCount").GetValue() == 2
        assert limit.SetValue(0) == 0
        step(refuse=True)
        assert item(DIAG + "Result").GetValue() == "refused"
        for _ in range(3):
            step()
        assert item(DIAG + "State").GetValue() == "unconfirmed"
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert limit.SetValue(8000) == 2

    with power_limit_lab(modbus=True) as (item, step):
        limit = item(LIMIT)
        step()
        for t in range(60):
            assert limit.SetValue(9000 - t) == 0
            step()
        assert item(DIAG + "CommandCount").GetValue() == 13
        assert limit.SetValue(0) == 0
        step()
        assert item(DIAG + "CommandWatts").GetValue() == 0
        step()
        assert limit.GetValue() == 0
        step(online=False)
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert limit.SetValue(1000) == 2
        for _ in range(6):
            step()
        assert limit.GetValue() == 30000
        assert item(DIAG + "State").GetValue() == "idle"


def gx_services(address):
    """Serve synthetic GX values on real, separate Venus connections."""
    from dbus_huaweisun2000_pvinverter import victron_reader as gx
    from simulate_victron_shadow import gx_sample

    sample = gx_sample()
    connections = []
    services = []

    def add(name, fields, prefix="", extra=None):
        bus = dbus.bus.BusConnection(address)
        connections.append(bus)
        service = VeDbusService(gx.PREFIX + name, bus=bus, register=False)
        for key, path in fields.items():
            service.add_path(path, sample[prefix + key], writeable=False)
        for path, value in (extra or {}).items():
            service.add_path(path, value, writeable=False)
        service.register()
        services.append(service)

    add(
        "system",
        gx.SYSTEM,
        extra={
            "/VebusService": gx.PREFIX + "vebus.test",
            "/ActiveBmsService": gx.PREFIX + "battery.test",
        },
    )
    add("settings", gx.SETTINGS)
    add("battery.test", gx.BATTERY)
    add("vebus.test", gx.VEBUS)
    add("solarcharger.a", gx.MPPT, "Mppt1/")
    add("solarcharger.b", gx.MPPT, "Mppt2/")
    sample["ChargeCurrentLimit"] = 0
    add("battery.replacement", gx.BATTERY)
    return services, connections


def check_shadow(address):
    """Run the real driver service against a read-only in-memory meter."""
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths
    from capture_shadow import samples, extended_samples
    from replay_victron_shadow import inputs
    from replay_shadow import replay

    server = dbus.bus.BusConnection(address)
    client = dbus.bus.BusConnection(address)
    reader = dbus.bus.BusConnection(address)
    services, connections = gx_services(address)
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
        SimpleNamespace(get=settings.get, get_vrm_instance=lambda: 1, dbus_conn=reader),
        _build_dbus_paths(),
        connector,
        service_factory=lambda name, **kw: VeDbusService(name, bus=server, **kw),
        timeout_add=lambda *_: None,
    )
    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    worker.start()
    try:

        def item(path):
            return dbus.Interface(client.get_object(name, path), BUS_ITEM)

        def wait_for(path, value):
            obj = item("/Diagnostics/Shadow/Victron/" + path)
            deadline = time.monotonic() + 3
            while unwrap_dbus_value(obj.GetValue()) != value:
                assert time.monotonic() < deadline, (path, obj.GetValue())
                time.sleep(0.01)
            return obj

        wait_for("MpptPower", 3000)
        wait_for("ChargeCurrentLimit", 320)
        wait_for("ActiveInput", 1)
        GLib.idle_add(driver._update)
        wait_for("State", "recovering")

        def second_poll():
            driver.diagnostics.meter._next_poll = 0
            driver._update()
            driver.diagnostics.poll_victron()
            return False

        GLib.idle_add(second_poll)
        wait_for("State", "grid")
        gx_limit = wait_for("Limit", 11950)
        assert gx_limit.SetValue(7000) != 0
        assert gx_limit.GetValue() == 11950
        paths = item("/").GetValue()
        panel = "/Diagnostics/PowerControl/"
        fields = [
            "/" + k.lstrip("/") for k in paths if k.lstrip("/").startswith(panel[1:])
        ]
        assert item(panel + "Mode").GetValue() == "Total"
        assert item(panel + "MaxPower").GetValue() == 30000
        assert item(panel + "Position").GetValue() == 2
        assert item(panel + "ShadowMode").GetValue() == 1
        assert item(panel + "PowerControl").GetValue() == 0
        assert len(fields) >= 12
        for key in fields:
            assert item(key).SetValue(1) != 0
        assert item(panel + "PowerControl").GetValue() == 0
        source = dbus.Interface(
            client.get_object(
                name, "/", introspect=False, follow_name_owner_changes=True
            ),
            BUS_ITEM,
        )
        record = next(extended_samples(source.GetValue, 1))
        stamp, live, pair, gx_time, gx, pos = inputs(json.loads(json.dumps(record)))
        assert (
            pair["Generation"] == 12000 and pos == 2 and gx["ChargeCurrentLimit"] == 320
        )
        assert "Serial" not in record["pv"]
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

        def switch_bms():
            services[0]["/ActiveBmsService"] = "com.victronenergy.battery.replacement"
            driver.diagnostics.poll_victron()
            return False

        GLib.idle_add(switch_bms)
        wait_for("Limit", None)
        wait_for("ChargeCurrentLimit", None)

        def read_new_bms():
            driver.diagnostics.poll_victron()
            return False

        GLib.idle_add(read_new_bms)
        wait_for("ChargeCurrentLimit", 0)
        wait_for("Reason", "need-new-sample")
        GLib.idle_add(second_poll)
        wait_for("Reason", "need-two-samples")
        assert unwrap_dbus_value(gx_limit.GetValue()) is None
        GLib.idle_add(second_poll)
        wait_for("Limit", 8950)

        # No polling timer in this fixture. Only an ItemsChanged signal from
        # the selected service can withdraw this otherwise valid estimate.
        def restore_charge():
            with services[-1] as bms:
                bms["/Info/MaxChargeCurrent"] = 320
            return False

        GLib.idle_add(restore_charge)
        wait_for("Limit", None)
        wait_for("ChargeBudget", None)
        GLib.idle_add(read_new_bms)
        wait_for("ChargeCurrentLimit", 320)
        GLib.idle_add(second_poll)
        wait_for("Reason", "need-two-samples")
        GLib.idle_add(second_poll)
        wait_for("Limit", 11950)

        def disconnect():
            services[-1]["/Connected"] = 0
            services[-1]["/Connected"] = 1
            return False

        GLib.idle_add(disconnect)
        wait_for("Limit", None)
        wait_for("ChargeBudget", None)
        GLib.idle_add(read_new_bms)
        wait_for("ChargeCurrentLimit", 320)
        GLib.idle_add(second_poll)
        wait_for("Reason", "need-two-samples")
        GLib.idle_add(second_poll)
        wait_for("Limit", 11950)

        # Real ItemsChanged from the selected system. No poll or CCL change.
        def set_soc(value):
            with services[0] as system:
                system["/Dc/Battery/Soc"] = value
            return False

        for soc, budget, expected in ((100, 0, 8950), (99.9, 13000, 11950)):
            GLib.idle_add(set_soc, soc)
            wait_for("Limit", None)
            wait_for("ChargeBudget", None)
            GLib.idle_add(read_new_bms)
            wait_for("ChargeBudget", budget)
            GLib.idle_add(second_poll)
            wait_for("Reason", "need-two-samples")
            GLib.idle_add(second_poll)
            wait_for("Limit", expected)
        connections[-1].release_name("com.victronenergy.battery.replacement")
        wait_for("Limit", None)
        wait_for("ChargeBudget", None)
        connector.getData = lambda: None
        GLib.idle_add(driver._update)
        wait_for("State", "inverter-lost")
        assert unwrap_dbus_value(gx_limit.GetValue()) is None
        assert unwrap_dbus_value(limit.GetValue()) is None
        assert reads == [(37100, 39)] * 12
    finally:
        stop_private_loop(loop, worker, client, server, reader, *connections)


def check_meter_language(address):
    """Exercise both Venus language signals on the private test bus."""
    from dbus_huaweisun2000_pvinverter.meter_indicators import (
        MeterIndicators,
        SERVICE_NAME,
    )
    from dbus_huaweisun2000_pvinverter.settings import HuaweiSUN2000Settings
    from dbus_huaweisun2000_pvinverter.smart_meter import empty_snapshot
    from venus_backup import indicators as inspect_panel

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
        sample.update(
            {
                "L1/Power": 300,
                "L2/Power": -20,
                "L3/Power": -30,
                "Energy/Import": 100.0,
                "Energy/Export": 70.0,
            }
        )
        indicators.publish(sample)
        paths = item("/").GetItems()
        assert not any(key.startswith("/SwitchableOutput") for key in paths)
        today = item("/GenericInput/5/Settings/PrimaryLabel")
        remote = item("/GenericInput/11/Settings/PrimaryLabel")
        assert today.GetValue() == "Сьогодні"
        assert today.SetValue("Yesterday") != 0
        assert remote.GetValue() == "✳️ Експорт"
        local[path] = "en"
        assert changed.wait(2) and today.GetValue() == "Today"
        assert remote.GetValue() == "✳️ Export"
        changed.clear()
        with local as paths:
            paths[path] = "uk"
        assert changed.wait(2) and today.GetValue() == "Сьогодні"
        assert remote.GetValue() == "✳️ Експорт"
        assert item("/GenericInput/1/Value").GetValue() == -250
        report = inspect_panel(
            {"Diagnostics/SmartMeter/" + k: v for k, v in sample.items()},
            {str(k).lstrip("/"): v for k, v in item("/").GetValue().items()},
        )
        assert report == dict(
            connected=1, instance=101, readonly=True, gx=True, vrm=True, matched=True
        ), report
    finally:
        stop_private_loop(loop, worker, client, panel, gx)


def check_slow_reads(address):
    """A blocked Modbus read must not block the display on the GLib loop."""
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths
    from dbus_huaweisun2000_pvinverter.meter_indicators import SERVICE_NAME
    from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter

    server, panel, client = (dbus.bus.BusConnection(address) for _ in range(3))
    loop = GLib.MainLoop()
    worker = threading.Thread(target=loop.run, daemon=True)
    pv_started, pv_release, meter_started, meter_release = (
        threading.Event() for _ in range(4)
    )
    reads = []
    timers = []
    finished = threading.Event()
    failures = iter((False, True, False, False, False))
    discarded = threading.Event()
    watchdogs = []

    def pv():
        reads.append(("pv", threading.get_ident()))
        pv_started.set()
        assert pv_release.wait(22)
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
        if callback.__name__ == "watchdog":
            watchdogs.append(GLib.timeout_add(ms, callback))
            return watchdogs[-1]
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
        HistoryWriter() as writer,
        patch(
            "dbus_huaweisun2000_pvinverter.diagnostics.STATE_FILE",
            Path(tmp) / "meter.json",
        ),
    ):
        DbusSun2000Service(
            SERVICE,
            settings,
            _build_dbus_paths(),
            SimpleNamespace(
                getData=pv,
                discard_sample=discarded.set,
                invSun2000=SimpleNamespace(read_range=meter),
            ),
            service_factory=service,
            timeout_add=schedule,
            read_executor=reads_pool,
            writer=writer,
        )
        worker.start()
        try:

            def item(path, name=SERVICE_NAME):
                return dbus.Interface(client.get_object(name, path), BUS_ITEM)

            today = item("/GenericInput/5/Settings/PrimaryLabel")
            assert today.GetValue() == "Сьогодні"
            state = item("/Diagnostics/Storage/State", SERVICE)
            assert state.GetValue() == "idle"
            assert state.SetValue("busy") != 0
            assert item("/Diagnostics/Storage/Failures", SERVICE).GetValue() == 0
            GLib.idle_add(timers[0][1])
            assert pv_started.wait(2)
            assert today.GetValue(timeout=1) == "Сьогодні"
            pv_release.set()
            assert meter_started.wait(2)
            assert item("/Ac/Power", SERVICE).GetValue(timeout=1) == 1234
            assert len(timers) == 1
            assert today.GetValue(timeout=1) == "Сьогодні"
            assert not (Path(tmp) / "meter.json").exists()
            meter_release.set()
            assert finished.wait(2)
            assert item("/GenericInput/11/Value").GetValue() == -350
            assert writer.flush(2)
            primary = Path(tmp) / "meter.json"
            assert primary.read_bytes() == (Path(tmp) / "meter.json.bak").read_bytes()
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
            assert today.GetValue() == "Сьогодні"
            finished.clear()
            GLib.idle_add(timers[-1][1])
            assert finished.wait(2)
            assert len(timers) == 4 and timers[-1][0] <= 1000
            assert connected.GetValue() == 1 and visible.GetValue() == 4
            assert today.GetValue() == "Сьогодні"
            assert [op for op, _ in reads] == ["pv", "meter", "pv", "pv", "meter"]
            assert len({tid for _, tid in reads}) == 1

            # Leave the worker blocked past the TTL. Only the GLib watchdog
            # can invalidate the published values before the reply arrives.
            assert len(watchdogs) == 1
            pv_started.clear()
            pv_release.clear()
            finished.clear()
            power = item("/Ac/Power", SERVICE)
            GLib.idle_add(timers[-1][1])
            assert pv_started.wait(2)
            deadline = time.monotonic() + 17
            while connected.GetValue(timeout=1) or visible.GetValue(timeout=1):
                assert time.monotonic() < deadline
                time.sleep(0.1)
            assert unwrap_dbus_value(power.GetValue()) is None
            assert not finished.is_set() and not discarded.is_set()
            assert today.GetValue(timeout=1) == "Сьогодні"
            pv_release.set()
            assert finished.wait(2) and discarded.is_set()
            assert len(reads) == 6 and timers[-1][0] == 5000
            assert connected.GetValue() == 0
            assert unwrap_dbus_value(power.GetValue()) is None
            finished.clear()
            GLib.idle_add(timers[-1][1])
            assert finished.wait(2)
            assert connected.GetValue() == 1 and power.GetValue() == 1234
            assert visible.GetValue() == 4
        finally:
            pv_release.set()
            meter_release.set()
            for source in watchdogs:
                GLib.source_remove(source)
            stop_private_loop(loop, worker, client, panel, server)


def check_session_shutdown():
    """No Disconnected callback may escape into the next private GLib loop."""

    class InterruptedLab(Exception):
        pass

    events = []

    def register(address, client, server):
        client.call_on_disconnection(lambda _: events.append("client"))
        server.call_on_disconnection(lambda _: events.append("server"))

    site = SimpleNamespace(
        register=register,
        sample=lambda *args: None,
        publish=lambda model: None,
        close=lambda: None,
    )
    for fail in (False, True):
        events.clear()
        try:
            with power_limit_lab(site=site) as (item, step):
                step()
                limit = item(LIMIT)
                assert limit.GetValue() == 30000
                if fail:
                    raise InterruptedLab
        except InterruptedLab:
            assert fail
        else:
            assert not fail
        assert sorted(events) == ["client", "server"], events


def check_ownership():
    """Independent bus connections and actual loopback counter evidence."""
    from dbus.mainloop import NULL_MAIN_LOOP

    # These synchronous peers are torn down by the test thread while the
    # service receives NameOwnerChanged on GLib. Keep their lifetimes separate.
    def peer(address):
        return dbus.bus.BusConnection(address, mainloop=NULL_MAIN_LOOP)

    hub = "com.victronenergy.hub4"
    for fault in (
        "foreign-sender",
        "owner-lost",
        "foreign-limit",
        "writer-lost",
        "writer-replaced",
    ):

        def register(address, client, server):
            site.owner = peer(address)
            site.owner.request_name(hub)
            site.address = address
            if fault.startswith("writer-"):
                site.writer = peer(address)
                site.controller_sender = lambda owner, sender: (
                    owner == site.owner.get_unique_name()
                    and sender in (owner, site.writer.get_unique_name())
                )

        def close():
            writer = getattr(site, "writer", None)
            if writer is not None and writer.get_is_connected():
                writer.close()
            site.owner.close()

        site = SimpleNamespace(
            register=register,
            sample=lambda *args: None,
            request=lambda *args: None,
            publish=lambda model: None,
            close=close,
        )
        with power_limit_lab(
            site=site, guard_owner=True, modbus=True, retained_limit=True
        ) as (item, step):
            step()
            bus = getattr(site, "writer", site.owner)
            limit = dbus.Interface(
                bus.get_object(SERVICE, LIMIT, introspect=False), BUS_ITEM
            )
            assert limit.SetValue(9000) == 0
            step()
            assert step()["accepted"] == 1
            assert item(DIAG + "Ownership").GetValue() == "bound"
            assert limit.SetValue(7000) == 0
            if fault.startswith("writer-"):
                limit = dbus.Interface(
                    site.owner.get_object(SERVICE, LIMIT, introspect=False), BUS_ITEM
                )
                if fault == "writer-replaced":
                    assert limit.SetValue(7000) == 2
                unique = site.writer.get_unique_name()
                site.writer.close()
                deadline = time.monotonic() + 2
                while site.owner.name_has_owner(unique):
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
            elif fault == "foreign-sender":
                assert item(LIMIT).SetValue(7000) == 2
            elif fault == "owner-lost":
                site.owner.release_name(hub)
                step()
                site.owner.close()
                site.owner = peer(site.address)
                site.owner.request_name(hub)
                limit = dbus.Interface(
                    site.owner.get_object(SERVICE, LIMIT, introspect=False), BUS_ITEM
                )
            else:
                step(dongle_event=("external-limit", 6200))
            assert step()["accepted"] == 1, fault
            assert item(DIAG + "Ownership").GetValue() == fault, fault
            assert limit.SetValue(8000) == 2
            assert unwrap_dbus_value(limit.GetValue()) is None
            assert item(DIAG + "ReadbackWatts").GetValue() == (
                6200 if fault == "foreign-limit" else 9000
            )


def main():
    def run(check, *args):
        print(f"  ESS {check.__name__}", file=sys.stderr)
        check(*args)

    run(check_session_shutdown)
    run(check_ownership)
    run(check_power_limit)
    run(check_dongle)
    with private_bus() as address:
        run(check_shadow, address)
    with private_bus() as address:
        run(check_meter_language, address)
        run(check_slow_reads, address)


if __name__ == "__main__":
    main()
