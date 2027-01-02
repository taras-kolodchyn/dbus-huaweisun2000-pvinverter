"""Own driver startup, recovery state and ordered shutdown outside D-Bus adapters."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from . import bootstrap, recovery
from .history_writer import HistoryWriter
from .poll_watchdog import ModbusStall

if TYPE_CHECKING:
    from contextlib import ExitStack
    from .connector_modbus import ModbusDataCollector2000Delux
    from .device_worker import Reader
    from .lifecycle import Lifecycle
    from .settings import HuaweiSUN2000Settings
    from .telemetry import Row


def run_driver(
    stack: ExitStack,
    settings: HuaweiSUN2000Settings,
    run: Lifecycle,
    serve: Callable[
        [
            HuaweiSUN2000Settings,
            ModbusDataCollector2000Delux,
            Row,
            Reader,
            Lifecycle,
            HistoryWriter,
        ],
        None,
    ],
) -> None:
    settings.request_restart = run.request_stop
    guard = recovery.reserve(run)
    if run.stopping:
        return
    if guard is not None:
        guard.check_endpoint(settings)
    writer = stack.enter_context(HistoryWriter())
    found = bootstrap.discover(settings, run, stack)
    if found is None:
        return
    modbus, staticdata, reads = found
    if guard is not None:
        guard.verify(modbus.identity)
    if run.managed:
        # A frozen loop cannot run a shutdown hook. Bind before registering
        # the service, then checkpoint the first verified rating on the reader.
        guard = recovery.Recovery(modbus.identity, guard.attempts if guard else ())
        guard.save()
        modbus.on_verified_rating = guard.save
    try:
        serve(settings, modbus, staticdata, reads, run, writer)
    except ModbusStall:
        stack.close()
        recovery.arm(modbus.identity, guard)
        raise
    if guard is not None and modbus.power_sample_valid:
        stack.close()
        recovery.STATE.unlink(missing_ok=True)
