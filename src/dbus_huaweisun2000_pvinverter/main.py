#!/usr/bin/env python3

"""Publish SUN2000 measurements and read-only diagnostics on Venus D-Bus."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from gi.repository import GLib
from dbus.mainloop.glib import DBusGMainLoop

from .connector_modbus import ModbusDataCollector2000Delux
from . import (
    meter_indicators,
    power_panel,
    power_readiness,
    pv_diagnostics,
    power_shadow,
    victron_shadow,
)
from .victron_reader import VictronReader
from .meter_energy import MeterEnergy, STATE_FILE
from .service_paths import (
    add_identity,
    add_measurements,
    SMART_METER_ROOT,
    _format_smart_meter,
    _is_missing_static_metadata,
    _build_dbus_paths as _build_dbus_paths,
)
from .formatters import FORMATTERS  # noqa: F401 - retained for service clients
from .telemetry import Row as Sample
from .polling import PollState
from .poll_watchdog import Expiry
from .poll_cycle import Invalidation, PVObservation, PollCoordinator
from .publication import PVPublisher
from .shadow_coordinator import ShadowCoordinator
from .settings import HuaweiSUN2000Settings
from .smart_meter import SmartMeterMonitor, empty_snapshot
from . import config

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
        read_executor: ThreadPoolExecutor | None = None,
        monitor: pv_diagnostics.Monitor | None = None,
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
        meter_mode = settings.get("smart_meter")
        self._add_diagnostics(meter_mode)
        self._monitor = monitor
        language = self._add_panel(meter_mode)
        if monitor is not None:
            monitor.language = language
            data_connector.enable_diagnostics(alarms=monitor.alarms)
            for key, initial in monitor.update(None, time.time()).items():
                self._dbusservice.add_path(
                    pv_diagnostics.ROOT + key, initial, writeable=False
                )
        self._dbusservice.register()
        if meter_mode == config.SMART_METER_INDICATORS:
            self._start_indicators(service_factory, serialnumber, language)

        self._cycle = PollCoordinator(
            data_connector,
            PVPublisher(self._dbusservice, servicename, initial_poll),
            executor=read_executor,
            meter=self._smart_meter,
            probe=self._probe,
            monitor=monitor,
            schedule=self._schedule_next_update,
            on_pv=lambda watts: self._refresh_panel(watts=watts),
            on_meter=self._meter_result,
            on_probe=self._probe_result,
            on_expire=self._expire,
        )
        if self._gx_reader is not None:
            self._poll_victron()
            self._timeout_add(2000, self._poll_victron)
        if read_executor is not None:
            self._timeout_add(1000, self._cycle.watchdog)
        self._schedule_next_update(initial_poll.interval_ms)

    def _add_diagnostics(self, meter_mode: int | None) -> None:
        settings = self._settings
        data_connector = self._data_connector
        self._smart_meter = None
        self._indicators: meter_indicators.MeterIndicators | None = None
        self._shadow: ShadowCoordinator | None = None
        self._shadow_enabled = settings.get("shadow_mode") == 1
        self._gx_reader = None
        self._probe = None
        if settings.get("power_probe") == 1:
            self._probe = power_readiness.PowerProbe(
                data_connector.invSun2000.read_range
            )
            for name, value in power_readiness.empty().items():
                self._dbusservice.add_path(
                    power_readiness.ROOT + name, value, writeable=False
                )
        if meter_mode in (1, config.SMART_METER_INDICATORS):
            self._smart_meter = SmartMeterMonitor(data_connector.invSun2000.read_range)
            for name, value in empty_snapshot("waiting").items():
                self._dbusservice.add_path(
                    SMART_METER_ROOT + name,
                    value,
                    writeable=False,
                    gettextcallback=_format_smart_meter,
                )
        if self._shadow_enabled:
            state = "waiting" if self._smart_meter is not None else "meter-disabled"
            for name, value in power_shadow.empty(state).items():
                self._dbusservice.add_path(
                    power_shadow.ROOT + name, value, writeable=False
                )
            for name, value in victron_shadow.empty(state).items():
                self._dbusservice.add_path(
                    victron_shadow.ROOT + name, value, writeable=False
                )
            if self._smart_meter is not None:
                bus = getattr(settings, "dbus_conn", None)
                if bus is not None and hasattr(bus, "call_async"):
                    self._gx_reader = VictronReader(bus)
                self._shadow = ShadowCoordinator(
                    self._dbusservice,
                    self._gx_reader,
                    lambda: settings.get("position"),
                    lambda data: self._refresh_panel(gx=data),
                )

    def _add_panel(self, meter_mode: int | None) -> str | None:
        settings = self._settings
        self._panel_inputs = None
        language = None
        preview = self._shadow_enabled or self._probe is not None
        if (
            self._monitor is not None
            or preview
            or meter_mode == config.SMART_METER_INDICATORS
        ):
            watch = getattr(settings, "watch_gui_language", None)
            if watch is not None:
                language = watch(self._on_gui_language)
        if preview:
            self._panel_inputs = dict(
                language=language,
                shadow=self._shadow_enabled,
                position=settings.get("position"),
                probe=power_readiness.empty() if self._probe is not None else None,
                gx=dict(
                    State="meter-disabled" if self._smart_meter is None else "waiting"
                ),
            )
            self._panel: Sample | None = power_panel.view(**self._panel_inputs)
            for name, value in self._panel.items():
                self._dbusservice.add_path(
                    power_panel.ROOT + name, value, writeable=False
                )
        return language

    def _start_indicators(
        self,
        service_factory: Callable[..., VeDbusService],
        serialnumber: str,
        language: str | None,
    ) -> None:
        settings = self._settings
        try:
            instance = settings.get_indicator_instance()
            # The PV service already exports "/" on the default bus.
            # Settings uses a private connection on the same D-Bus.
            service = service_factory(
                meter_indicators.SERVICE_NAME,
                bus=settings.dbus_conn,
                register=False,
            )
            zone = settings.get_meter_timezone()
            identity = (
                settings.get("modbus_host")
                if _is_missing_static_metadata(serialnumber)
                else serialnumber
            )
            energy = MeterEnergy(
                STATE_FILE,
                source=f"{identity}/{settings.get('modbus_unit')}/{zone}",
                zone=zone,
            )
            self._indicators = meter_indicators.MeterIndicators(
                service, instance, energy, language=language
            )
        except Exception:
            LOG.exception("Smart Meter indicators unavailable, keeping diagnostics")

    def _on_gui_language(self, language: str | None) -> None:
        if self._monitor is not None:
            self._monitor.language = language
        self._refresh_panel(language=language)
        if self._indicators is not None:
            self._indicators.set_language(language)

    def _refresh_panel(self, **changes: Any) -> None:
        if self._panel_inputs is None:
            return
        try:
            self._panel_inputs.update(changes)
            row = power_panel.view(**self._panel_inputs)
            if row != self._panel:
                with self._dbusservice as service:
                    for key, value in row.items():
                        if self._panel is None or self._panel[key] != value:
                            service[power_panel.ROOT + key] = value
                self._panel = row
        except Exception:
            # An interrupted batch may already have changed some values.
            # Republish every field on the next refresh, including invalids.
            self._panel = None
            LOG.exception("Could not refresh power control diagnostics")

    def _schedule_next_update(self, delay_ms: int) -> None:
        self._timeout_add(max(int(delay_ms), 100), self._update)

    def _update(self) -> bool:
        return self._cycle.update()

    def _expire(self, notice: Invalidation) -> None:
        pv_lost = notice.event is not Expiry.PAIR
        if self._shadow is not None:
            self._shadow.expire(pv_lost, notice.failed_pv)
        if self._smart_meter is not None:
            state = "inverter-offline" if pv_lost else "offline"
            self._publish_smart_meter(empty_snapshot(state))
        if pv_lost and self._probe is not None:
            self._probe_result(power_readiness.empty("unavailable"))

    def _meter_result(
        self, observation: PVObservation, snapshot: Sample | None, publish: bool
    ) -> None:
        if publish and snapshot is not None:
            self._publish_smart_meter(snapshot)
        if self._shadow is not None:
            self._shadow.observe(observation, snapshot)

    def _probe_result(self, row: Sample | None) -> None:
        if row is None:
            self._refresh_panel(probe=power_readiness.empty("error"))
            return
        with self._dbusservice as service:
            for key, value in row.items():
                service[power_readiness.ROOT + key] = value
        self._refresh_panel(probe=row)

    def _poll_victron(self) -> bool:
        return self._shadow is not None and self._shadow.poll()

    def _publish_smart_meter(self, snapshot: Sample) -> None:
        with self._dbusservice as s:
            for name, value in snapshot.items():
                s[SMART_METER_ROOT + name] = value
        if self._indicators is not None:
            try:
                self._indicators.publish(snapshot)
            except Exception:
                LOG.exception("Could not update Smart Meter indicators")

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
            self._refresh_panel(position=position)
            LOG.info("Updated runtime position to %d", position)
            return True

        if path == "/CustomName":
            custom_name = str(value)
            self._settings.set("custom_name", custom_name)
            LOG.info("Updated runtime custom name to %s", custom_name)
            return True

        logging.debug("someone else updated %s to %s" % (path, value))
        return True  # accept the change


def exit_mainloop(mainloop: GLib.MainLoop) -> None:
    mainloop.quit()


def _is_unconfigured_host(host: object) -> bool:
    return str(host).strip() in config.UNCONFIGURED_MODBUS_HOSTS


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

    settings = HuaweiSUN2000Settings()
    logging.info(f"VRM pvinverter instance: {settings.get_vrm_instance()}")
    logging.info(
        f"Settings: ModbusHost '{settings.get('modbus_host')}', ModbusPort "
        f"'{settings.get('modbus_port')}', ModbusUnit '{settings.get('modbus_unit')}'"
    )
    logging.info(
        f"Settings: CustomName '{settings.get('custom_name')}', Position "
        f"'{settings.get('position')}', UpdateTimeMS "
        f"'{settings.get('update_time_ms')}', "
        f"PhaseTypeOverride '{settings.get('phase_type_override')}'"
    )
    logging.info(
        f"Settings: PowerCorrectionFactor "
        f"'{settings.get('power_correction_factor')}'"
    )

    modbus, staticdata = _discover(settings)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="modbus") as reads:
        try:
            _serve(settings, modbus, staticdata, reads)
        except Exception:
            LOG.exception("Error in main loop")


def _discover(
    settings: HuaweiSUN2000Settings,
) -> tuple[ModbusDataCollector2000Delux, Sample]:
    while _is_unconfigured_host(settings.get("modbus_host")):
        # This catches the initial setting and allows the service
        # to be installed without configuring it first
        logging.warning(
            "Please configure the modbus host and other settings in the VenusOS GUI "
            f"(current setting: {settings.get('modbus_host')})"
        )
        # Running a mainloop means we'll be notified about config
        # changes and exit in that case
        # (which restarts the service)
        mainloop = GLib.MainLoop()
        mainloop.run()

    modbus = ModbusDataCollector2000Delux(
        host=settings.get("modbus_host"),
        port=settings.get("modbus_port"),
        modbus_unit=settings.get("modbus_unit"),
        power_correction_factor=settings.get("power_correction_factor"),
    )

    while True:
        staticdata = modbus.getStaticData(
            phase_type_override=settings.get("phase_type_override")
        )
        if staticdata is None:
            logging.error(
                "Didn't receive static data from modbus, error is above. Sleeping "
                "10 seconds before retrying."
            )
            # Again we sleep in the mainloop in order to pick up config changes
            mainloop = GLib.MainLoop()
            GLib.timeout_add(10000, exit_mainloop, mainloop)
            mainloop.run()
            continue
        break

    modbus.set_phase_type(staticdata.get("PhaseType"))

    return modbus, staticdata


def _serve(
    settings: HuaweiSUN2000Settings,
    modbus: ModbusDataCollector2000Delux,
    staticdata: Sample,
    reads: ThreadPoolExecutor,
) -> None:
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
        monitor=pv_diagnostics.configured(settings, staticdata["SN"]),
    )
    logging.info(
        "Connected to dbus, and switching over to GLib.MainLoop() " "(= event based)"
    )
    mainloop = GLib.MainLoop()
    oneshot_env = os.getenv("DBUS_HUAWEISUN2000_ONESHOT")
    if oneshot_env is not None:
        try:
            timeout_ms = max(int(oneshot_env), 100)
        except ValueError:
            timeout_ms = settings.get("update_time_ms") * 2

        def stop_loop() -> bool:
            logging.info(
                "Oneshot mode active, stopping main loop after %d ms",
                timeout_ms,
            )
            mainloop.quit()
            return False

        GLib.timeout_add(timeout_ms, stop_loop)
    mainloop.run()


if __name__ == "__main__":
    main()
