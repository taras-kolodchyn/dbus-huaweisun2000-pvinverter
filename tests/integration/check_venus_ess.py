"""Exercise real BusItem calls on a new private bus in the Venus Docker image."""

from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import dbus

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "tools")]

from simulate_dbus_power_limit import (  # noqa: E402
    BUS_ITEM,
    DIAG,
    LIMIT,
    SERVICE,
    power_limit_lab,
    private_bus,
)
from ve_utils import unwrap_dbus_value  # noqa: E402
from venus_monitoring import (  # noqa: E402
    check_shadow,
    check_meter_language,
    check_slow_reads,
    gx_services,
)

__all__ = [
    "check_shadow",
    "check_meter_language",
    "check_slow_reads",
    "gx_services",
    "private_bus",
    "power_limit_lab",
    "main",
]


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
