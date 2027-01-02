"""Own the private daemon, GLib worker and Venus exports of an offline lab."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
import subprocess
import threading
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator
    from dbus.bus import BusConnection
    from gi.repository import GLib
    from vedbus import VeDbusService
    from simulation_types import LabSite


def unexport_service(service: VeDbusService) -> None:
    """Release the native object-path registrations before closing their bus."""
    # The pinned velib implements idempotent service teardown only in __del__.
    # Waiting for GC cannot break the references held by libdbus.
    service.__del__()


@contextmanager
def private_bus() -> Iterator[str]:
    """Start our own daemon. Never take an address from the caller or environment."""
    from dbus.mainloop.glib import DBusGMainLoop, threads_init

    threads_init()
    DBusGMainLoop(set_as_default=True)
    with subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    ) as daemon:
        try:
            assert daemon.stdout is not None
            address = daemon.stdout.readline().strip()
            if not address.startswith("unix:"):
                raise RuntimeError("Expected a private Unix D-Bus address")
            yield address
        finally:
            daemon.terminate()


def drain_private_bus() -> None:
    """Dispatch queued disconnects while the lab still owns its connections."""
    from gi.repository import GLib

    # close() queues Disconnected on the process-wide context. A subsequent
    # loop must never dispatch it while Python is releasing the old wrappers.
    context = GLib.MainContext.default()
    deadline = monotonic() + 2
    while context.iteration(False):
        if monotonic() >= deadline:
            raise TimeoutError("Private GLib context did not drain")


def stop_private_loop(
    loop: GLib.MainLoop,
    worker: threading.Thread,
    *connections: BusConnection,
    site: LabSite | None = None,
    exports: ExitStack | None = None,
) -> None:
    """Hand the private context back to the caller before closing any peers."""
    from gi.repository import GLib

    if worker.is_alive():
        # An immediate exit can race the worker entering run().
        GLib.idle_add(loop.quit)
        worker.join(timeout=3)
        if worker.is_alive():
            raise TimeoutError("Private GLib worker did not stop")
    with ExitStack() as cleanup:
        cleanup.callback(drain_private_bus)
        for bus in reversed(connections):
            cleanup.callback(bus.close)
        if exports is not None:
            cleanup.callback(exports.close)
        if site is not None:
            site.close()
