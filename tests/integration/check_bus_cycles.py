"""Stress the real Venus exports and GLib on successive private daemons."""

from contextlib import ExitStack
import gc
import json
import os
from pathlib import Path
import sys
import threading
import weakref
from types import SimpleNamespace

import dbus
from gi.repository import GLib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
from simulate_dbus_power_limit import LIMIT, power_limit_lab  # noqa: E402
from private_dbus import drain_private_bus, private_bus  # noqa: E402
from vedbus import VeDbusService  # noqa: E402
from dbus_huaweisun2000_pvinverter.gx_events import GXEvents, SIGNALS  # noqa: E402


def resident_kib():
    return (
        int(Path("/proc/self/statm").read_text().split()[1])
        * os.sysconf("SC_PAGE_SIZE")
        // 1024
    )


def resources():
    gc.collect()
    gc.collect()
    assert not GLib.MainContext.default().pending(), "pending GLib events"
    return dict(
        services=sum(isinstance(o, VeDbusService) for o in gc.get_objects()),
        threads=len(threading.enumerate()),
        tasks=len(os.listdir("/proc/self/task")),
        descriptors=len(os.listdir("/proc/self/fd")),
    )


def check_match_recovery():
    """Reject AddMatch after dbus-python has installed its local receiver."""

    class TransientBus(dbus.bus.BusConnection):
        blocked = True
        cleanup_blocked = True
        rejected = 0

        def remove_signal_receiver(self, *args, **kwargs):
            if self.cleanup_blocked:
                raise dbus.DBusException("cleanup unavailable")
            return super().remove_signal_receiver(*args, **kwargs)

        def add_match_string(self, rule):
            if self.blocked and (
                "/Info/MaxChargeCurrent" in rule or "ItemsChanged" in rule
            ):
                self.rejected += 1
                raise dbus.DBusException("temporary rejection")
            return super().add_match_string(rule)

    with ExitStack() as stack:
        address = stack.enter_context(private_bus())
        stack.callback(drain_private_bus)
        bus = TransientBus(address)
        stack.callback(bus.close)
        events = GXEvents(bus, lambda: None)
        assert events.ensure(0)
        assert SIGNALS - events.active == {
            "ItemsChanged",
            "PropertiesChanged/Info/MaxChargeCurrent",
        }
        assert events.ensure(1) and len(events.active) == 20
        for tick in range(2, 86400, 2):
            assert events.ensure(tick)
        assert bus.rejected == 2, "duplicated local receivers while cleanup failed"
        bus.blocked = False
        assert events.ensure(86400) and len(events.active) == 20
        bus.cleanup_blocked = False
        assert events.ensure(86430) and events.active == SIGNALS
        events.close()
        released = weakref.ref(events)
        del events
        gc.collect()
        assert released() is None, "live bus retained a local receiver"


def cycle():
    peers = []

    def register(address, client, server):
        events = GXEvents(client, lambda: None)
        site.close = events.close
        assert events.ensure(0) and events.active == SIGNALS
        peers.extend(weakref.ref(obj) for obj in (client, server, events))

    site = SimpleNamespace(
        register=register,
        close=lambda: None,
        publish=lambda model: None,
        sample=lambda *args: None,
    )
    with power_limit_lab(site=site) as (item, step):
        step()
        assert item(LIMIT).GetValue() == 30000
    return peers


def check(count=1000):
    check_match_recovery()
    # Load bindings and warm the allocator before measuring the steady state.
    for _ in range(10):
        cycle()
    baseline = resources()
    start = peak = resident_kib()
    assert baseline["services"] == 0, baseline
    peers = []
    for n in range(1, count + 1):
        peers.extend(cycle())
        if n % 50 and n != count:
            continue
        current = resources()
        assert current == baseline, (n, baseline, current)
        assert not any(ref() is not None for ref in peers), n
        peers.clear()
        peak = max(peak, resident_kib())
    # Objects must disappear every batch. RSS also includes allocator arenas.
    assert peak - start < 16384, (start, peak)
    print(
        json.dumps(
            dict(
                private_bus_cycles=count,
                matches_per_cycle=len(SIGNALS),
                **baseline,
                peak_rss_growth_kib=peak - start,
            )
        )
    )


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    check()
