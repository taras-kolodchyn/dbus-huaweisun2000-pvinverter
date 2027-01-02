#!/usr/bin/env python3

"""Publish SUN2000 measurements and read-only diagnostics on Venus D-Bus."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from typing import Any

from gi.repository import GLib
from dbus.mainloop.glib import DBusGMainLoop

from . import bootstrap, config, lifecycle, pv_diagnostics, recovery
from .connector_modbus import ModbusDataCollector2000Delux
from .diagnostics import Diagnostics, load_meter
from .meter_energy import MeterEnergy
from .device_worker import Reader
from .history_writer import HistoryWriter
from .service_paths import (
    add_identity,
    add_measurements,
    _build_dbus_paths as _build_dbus_paths,
)
from .formatters import FORMATTERS  # noqa: F401 - retained for service clients
from .telemetry import Row as Sample
from .polling import PollState
from .poll_cycle import PollCoordinator
from .poll_watchdog import ModbusStall
from .publication import PVPublisher
from .settings import HuaweiSUN2000Settings

try:  # Prefer the environment-provided vedbus, but fall back to Venus OS path.
    from vedbus import VeDbusService
except ModuleNotFoundError:  # pragma: no cover - exercised only on target hardware
    sys.path.insert(
        1,
        os.path.join(
            os.path.dirname(__file__),
            "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python",
        ),
    )
    try:
        from vedbus import VeDbusService
    except ModuleNotFoundError as err:  # pragma: no cover - indicates misconfigured env
        raise RuntimeError(
            "Unable to import vedbus. Ensure velib_python is available on PYTHONPATH."
        ) from err

LOG = logging.getLogger(__name__)


class _RuntimeNoiseFilter(logging.Filter):
    NOISY_MESSAGES = {"start update", "end update"}
    NOISY_PREFIXES = ("set /",)

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.name == "root" and (
            message in self.NOISY_MESSAGES
            or any(message.startswith(prefix) for prefix in self.NOISY_PREFIXES)
        ):
            return False
        return True


class DbusSun2000Service:
    def __init__(
        self,
        servicename: str,
        settings: HuaweiSUN2000Settings,
        paths: Mapping[str, Sample],
        data_connector: ModbusDataCollector2000Delux,
        serialnumber: str = "X",
        partnumber: str = "X",
        productname: str = "Huawei Sun2000 PV-Inverter",
        firmware_version: str = "1.0",
        software_version: str = "",
        hardware_version: str | None = "0",
        model_id: int = 0,
        phase_type: str = "Unknown",
        *,
        service_factory: Callable[..., VeDbusService] = VeDbusService,
        timeout_add: Callable[[int, Callable[[], bool]], object] = GLib.timeout_add,
        read_executor: Reader | None = None,
        monitor: pv_diagnostics.Monitor | None = None,
        writer: HistoryWriter | None = None,
        energy: MeterEnergy | None = None,
        post: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._dbusservice = service_factory(servicename, register=False)
        self._settings = settings
        self._data_connector = data_connector
        self._timeout_add = timeout_add
        initial_poll = PollState(max(int(settings.get("update_time_ms")), 100))
        add_identity(
            self._dbusservice,
            settings,
            self._handlechangedvalue,
            __file__,
            serialnumber,
            partnumber,
            productname,
            firmware_version,
            software_version,
            hardware_version,
            model_id,
            phase_type,
        )
        add_measurements(
            self._dbusservice, initial_poll, self._handlechangedvalue, paths
        )
        diag = self.diagnostics = Diagnostics(
            self._dbusservice, settings, data_connector, monitor, writer
        )
        self._dbusservice.register()
        if settings.get("smart_meter") == config.SMART_METER_INDICATORS:
            diag.start_indicators(service_factory, serialnumber, energy)

        self._cycle = PollCoordinator(
            data_connector,
            PVPublisher(self._dbusservice, servicename, initial_poll),
            executor=read_executor,
            meter=diag.meter,
            probe=diag.probe,
            monitor=monitor,
            schedule=self._schedule_next_update,
            on_pv=lambda watts: diag.refresh_panel(watts=watts),
            on_meter=diag.meter_result,
            on_probe=diag.probe_result,
            on_expire=diag.expire,
            post=post,
        )
        if diag.reader is not None:
            diag.poll_victron()
            self._timeout_add(2000, diag.poll_victron)
        if read_executor is not None:
            self._last_tick = time.monotonic()
            self._timeout_add(1000, self.watchdog)
        self._schedule_next_update(initial_poll.interval_ms)

    def watchdog(self) -> bool:
        now = time.monotonic()
        lag = max(0.0, now - self._last_tick - 1)
        self._last_tick = now
        self._cycle.watchdog()
        self.diagnostics.storage_tick(
            round(lag * 1000, 1), self._cycle.recovered, self._cycle.last_recovery
        )
        return True

    def _schedule_next_update(self, delay_ms: int) -> None:
        self._timeout_add(max(int(delay_ms), 100), self._update)

    def _update(self) -> bool:
        return self._cycle.update()

    def _handlechangedvalue(self, path: str, value: Any) -> bool:
        if path == "/Position":
            try:
                position = int(value)
                if isinstance(value, bool) or (
                    not isinstance(value, str) and value != position
                ):
                    return False
            except (TypeError, ValueError, OverflowError):
                LOG.warning("Rejecting invalid position value: %r", value)
                return False

            if position < 0 or position > 2:
                LOG.warning("Rejecting out-of-range position value: %r", value)
                return False

            self._settings.set("position", position)
            self.diagnostics.refresh_panel(position=position)
            LOG.info("Updated runtime position to %d", position)
            return True

        if path == "/CustomName":
            custom_name = str(value)
            self._settings.set("custom_name", custom_name)
            LOG.info("Updated runtime custom name to %s", custom_name)
            return True

        logging.debug("someone else updated %s to %s" % (path, value))
        return True  # accept the change


def _configure_logging() -> None:
    handler = logging.StreamHandler()
    handler.addFilter(_RuntimeNoiseFilter())
    logging.basicConfig(
        format="%(asctime)s,%(msecs)d %(name)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=config.LOGGING,
        handlers=[handler],
        force=True,
    )
    logging.getLogger("pymodbus").setLevel(logging.WARNING)
    logging.getLogger("dbus").setLevel(logging.WARNING)


def main() -> None:
    _configure_logging()
    DBusGMainLoop(set_as_default=True)
    try:
        with ExitStack() as stack:
            settings = HuaweiSUN2000Settings()
            stack.callback(settings.dbus_conn.close)
            run = stack.enter_context(lifecycle.Lifecycle())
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
            try:
                _serve(settings, modbus, staticdata, reads, run, writer)
            except ModbusStall:
                stack.close()
                recovery.arm(modbus.identity, guard)
                raise
            if guard is not None and modbus.power_sample_valid:
                recovery.STATE.unlink(missing_ok=True)
    except Exception:
        LOG.exception("Error in main loop")
        raise SystemExit(1) from None


def _serve(
    settings: HuaweiSUN2000Settings,
    modbus: ModbusDataCollector2000Delux,
    staticdata: Sample,
    reads: Reader,
    run: lifecycle.Lifecycle,
    writer: HistoryWriter,
) -> None:
    # Keep all settings and D-Bus calls on GLib. Pass only captured values
    # to the reader, which is idle between identity discovery and polling.
    serial = staticdata["SN"]
    zone = run.wait_for(settings.request_timezone(), "GX time zone", timeout=3)
    if run.stopping:
        return
    unit = settings.get("modbus_unit")
    host = settings.get("modbus_host")
    meter = settings.get("smart_meter") == config.SMART_METER_INDICATORS

    def restore() -> tuple[pv_diagnostics.Monitor | None, MeterEnergy | None]:
        health = pv_diagnostics.configured(serial, unit, zone, writer=writer)
        energy = load_meter(serial, host, unit, zone, writer) if meter else None
        return health, energy

    histories = run.wait_for(reads.submit(restore), "history restore")
    if histories is None:
        return
    monitor, energy = histories
    logging.info("Starting up")
    dbuspath = _build_dbus_paths()
    DbusSun2000Service(
        servicename="com.victronenergy.pvinverter.sun2000",
        settings=settings,
        paths=dbuspath,
        productname=staticdata["Model"],
        model_id=staticdata["ModelID"],
        serialnumber=staticdata["SN"],
        partnumber=staticdata["PN"],
        firmware_version=staticdata["FirmwareVersion"],
        software_version=staticdata["SoftwareVersion"],
        hardware_version=staticdata["HardwareVersion"],
        phase_type=staticdata.get("PhaseType", "Unknown"),
        data_connector=modbus,
        read_executor=reads,
        monitor=monitor,
        energy=energy,
        writer=writer,
        timeout_add=run.timer,
        post=run.post,
    )
    logging.info(
        "Connected to dbus, and switching over to GLib.MainLoop() " "(= event based)"
    )
    timeout_ms = None
    oneshot_env = os.getenv("DBUS_HUAWEISUN2000_ONESHOT")
    if oneshot_env is not None:
        try:
            timeout_ms = max(int(oneshot_env), 100)
        except ValueError:
            timeout_ms = settings.get("update_time_ms") * 2
        LOG.info("Oneshot mode active, stopping main loop after %d ms", timeout_ms)
    run.run(timeout_ms)


if __name__ == "__main__":
    main()
