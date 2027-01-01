#!/usr/bin/env python3

"""Publish SUN2000 measurements and read-only diagnostics on Venus D-Bus."""

from __future__ import annotations

import logging
import os
import platform
import sys
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, TypeVar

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
from .formatters import FORMATTERS
from .metrics import SERVICE_METRICS
from .polling import PollState
from .settings import HuaweiSUN2000Settings
from .smart_meter import FIELDS as METER_FIELDS, SmartMeterMonitor, empty_snapshot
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
Sample = dict[str, Any]
T = TypeVar("T")
SMART_METER_ROOT = "/Diagnostics/SmartMeter/"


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


def _is_missing_static_metadata(value: object) -> bool:
    if value is None:
        return True

    if isinstance(value, str):
        return value.strip().lower() in {"", "unknown", "x", "none"}

    return False


def _normalize_product_id(model_id: Any) -> int:
    try:
        product_id = int(float(model_id))
    except (TypeError, ValueError, OverflowError):
        return 0

    return product_id if product_id > 0 else 0


def _normalize_hardware_version(
    hardware_version: str | None, partnumber: str
) -> str | None:
    if _is_missing_static_metadata(hardware_version):
        if not _is_missing_static_metadata(partnumber):
            return partnumber
    return hardware_version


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
        service_factory: Callable[..., Any] = VeDbusService,
        timeout_add: Callable[[int, Callable[[], bool]], Any] = GLib.timeout_add,
        read_executor: ThreadPoolExecutor | None = None,
        monitor: pv_diagnostics.Monitor | None = None,
    ) -> None:
        self._dbusservice = service_factory(servicename, register=False)
        self._settings = settings
        self._data_connector = data_connector
        self._service_name = servicename
        self._timeout_add = timeout_add
        self._poll = PollState(max(int(settings.get("update_time_ms")), 100))
        self._add_identity(
            serialnumber,
            partnumber,
            productname,
            firmware_version,
            software_version,
            hardware_version,
            model_id,
            phase_type,
        )
        self._add_measurements(paths)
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

        # Keep the panel and the independent freshness check alive during retries.
        responsive = any(
            x is not None
            for x in (self._indicators, self._gx_reader, self._probe, monitor)
        )
        self._read_executor = read_executor if responsive else None
        if self._gx_reader is not None:
            self._poll_victron()
            self._timeout_add(2000, self._poll_victron)
        self._schedule_next_update(self._poll.interval_ms)

    def _add_identity(
        self,
        serialnumber: str,
        partnumber: str,
        productname: str,
        firmware_version: str,
        software_version: str,
        hardware_version: str | None,
        model_id: int,
        phase_type: str,
    ) -> None:
        settings = self._settings
        # Create the management objects, as specified in the ccgx dbus-api document
        self._dbusservice.add_path("/Mgmt/ProcessName", __file__)
        self._dbusservice.add_path(
            "/Mgmt/ProcessVersion",
            "Unknown version, and running on Python " + platform.python_version(),
        )
        self._dbusservice.add_path("/Mgmt/Connection", "Internal Modbus TCP/UDP")

        # Create the mandatory objects
        self._dbusservice.add_path("/DeviceInstance", settings.get_vrm_instance())
        self._dbusservice.add_path("/ProductId", _normalize_product_id(model_id))
        self._dbusservice.add_path("/ModelID", model_id)
        self._dbusservice.add_path("/ProductName", productname)
        self._dbusservice.add_path(
            "/CustomName",
            settings.get("custom_name"),
            writeable=True,
            onchangecallback=self._handlechangedvalue,
        )
        self._dbusservice.add_path("/FirmwareVersion", firmware_version)
        self._dbusservice.add_path("/Info/SoftwareVersion", software_version)
        self._dbusservice.add_path(
            "/HardwareVersion",
            _normalize_hardware_version(hardware_version, partnumber),
        )
        self._dbusservice.add_path("/Info/PhaseType", phase_type)
        self._dbusservice.add_path("/Connected", 1, writeable=True)

        self._dbusservice.add_path("/Role", "pvinverter")
        self._dbusservice.add_path(
            "/Position",
            settings.get("position"),
            writeable=True,
            onchangecallback=self._handlechangedvalue,
        )  # 0 = AC-In 1, 1 = AC-Out, 2 = AC-In 2
        self._dbusservice.add_path("/Serial", serialnumber)
        self._dbusservice.add_path("/Part", partnumber)
        self._dbusservice.add_path("/ErrorCode", 0)
        self._dbusservice.add_path("/StatusCode", None)

    def _add_measurements(self, paths: Mapping[str, Sample]) -> None:
        self._dbusservice.add_path("/Latency", None)
        self._dbusservice.add_path("/Diagnostics/DeviceStatus", None)
        for path, initial in self._poll.diagnostics().items():
            self._dbusservice.add_path(path, initial)
        for _path, _settings in paths.items():
            self._dbusservice.add_path(
                _path,
                _settings["initial"],
                gettextcallback=_settings.get("textformat", lambda p, v: v),
                writeable=_path not in ("/Ac/StatusCode", "/Status"),
                onchangecallback=self._handlechangedvalue,
            )

    def _add_diagnostics(self, meter_mode: int | None) -> None:
        settings = self._settings
        data_connector = self._data_connector
        self._smart_meter = None
        self._indicators: meter_indicators.MeterIndicators | None = None
        self._shadow = None
        self._victron = self._gx_reader = None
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
        if settings.get("shadow_mode") == 1:
            self._shadow = power_shadow.PowerShadow()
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
                self._victron = victron_shadow.VictronShadow()
                bus = getattr(settings, "dbus_conn", None)
                if hasattr(bus, "call_async"):
                    self._gx_reader = VictronReader(bus)

    def _add_panel(self, meter_mode: int | None) -> str | None:
        settings = self._settings
        self._panel_inputs = None
        language = None
        preview = self._shadow is not None or self._probe is not None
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
                shadow=self._shadow is not None,
                position=settings.get("position"),
                probe=power_readiness.empty() if self._probe is not None else None,
                gx=dict(
                    State="meter-disabled" if self._smart_meter is None else "waiting"
                ),
            )
            self._panel = power_panel.view(**self._panel_inputs)
            for name, value in self._panel.items():
                self._dbusservice.add_path(
                    power_panel.ROOT + name, value, writeable=False
                )
        return language

    def _start_indicators(
        self,
        service_factory: Callable[..., Any],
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

    def _read(
        self, operation: Callable[[], T], on_result: Callable[[Callable[[], T]], None]
    ) -> None:
        # Pass a callable so both paths raise read errors in the same handler.
        # D-Bus, history, language and period changes stay on the GLib thread.
        if self._read_executor is None:
            on_result(operation)
            return
        future = self._read_executor.submit(operation)
        future.add_done_callback(lambda done: GLib.idle_add(on_result, done.result))

    def _update(self) -> bool:
        self._read(
            self._data_connector.getData, partial(self._finish_pv, time.monotonic())
        )
        return False

    @staticmethod
    def _write_diagnostics(paths: Any, state: PollState) -> None:
        for path, value in state.diagnostics().items():
            paths[path] = value

    def _publish_pv(self, sample: Sample, latency: float) -> PollState:
        pending = self._poll.success(sample, time.time(), latency)
        with self._dbusservice as paths:
            for path, value in sample.items():
                if path in paths:
                    paths[path] = value
            paths["/Latency"] = latency
            paths["/Connected"] = 1
            if "/Ac/StatusCode" in paths:
                paths["/Ac/StatusCode"] = sample.get("/StatusCode")
            message = sample.get("status_message")
            if message or ("/Status" in paths and paths["/Status"]):
                paths["/Status"] = message or ""
            self._write_diagnostics(paths, pending)
        return pending

    def _publish_failure(self, error: Exception) -> PollState:
        failed = self._poll.failure()
        LOG.warning(
            "Update failed for %s (failure #%d, retry in %.1fs): %s",
            self._service_name,
            failed.consecutive,
            failed.delay_ms / 1000,
            error,
        )
        try:
            with self._dbusservice as paths:
                paths["/Connected"] = 0
                paths["/StatusCode"] = None
                paths["/Diagnostics/DeviceStatus"] = None
                if "/Ac/StatusCode" in paths:
                    paths["/Ac/StatusCode"] = None
                paths["/Status"] = f"Update failed: {error}"[:80]
                self._write_diagnostics(paths, failed)
        except Exception:
            # A broken D-Bus connection must not swallow the next poll.
            LOG.exception("Could not publish offline status")
        return failed

    def _finish_pv(self, start: float, result: Callable[[], Sample | None]) -> None:
        previous = self._poll
        try:
            meter_data = result()
            if meter_data is None:
                raise RuntimeError("Modbus returned no data")
            latency = round((time.monotonic() - start) * 1000, 1)
            self._poll = self._publish_pv(meter_data, latency)
        except Exception as error:
            meter_data = None
            self._poll = self._publish_failure(error)
        else:
            if previous.consecutive:
                LOG.info(
                    "Recovered %s after %d failed update(s)",
                    self._service_name,
                    previous.consecutive,
                )
            LOG.debug("Updated %s in %.1fms", self._service_name, latency)

        if self._monitor is not None:
            self._publish_health(self._monitor, meter_data is not None)
        next_delay_ms = self._poll.delay_ms
        if self._poll.mode != previous.mode:
            LOG.info(
                "Polling mode for %s changed to %s (%dms)",
                self._service_name,
                self._poll.mode,
                next_delay_ms,
            )
        # Commit PV first. Count meter time towards the polling interval but
        # don't start another cycle until this one has released the socket.
        if self._panel_inputs is not None:
            self._refresh_panel(
                watts=meter_data.get("/Ac/MaxPower") if meter_data else None
            )
        due = None
        if self._probe is None and (
            self._read_executor is None or self._smart_meter is None
        ):
            self._schedule_next_update(next_delay_ms)
        else:
            due = time.monotonic() + next_delay_ms / 1000
        if self._smart_meter is not None:
            self._read(
                partial(
                    self._smart_meter.poll,
                    inverter_connected=self._poll.consecutive == 0,
                ),
                partial(self._finish_meter, meter_data, start, due),
            )
        elif self._probe is not None and due is not None:
            self._poll_probe(self._probe, meter_data, due)

    def _publish_health(self, monitor: pv_diagnostics.Monitor, online: bool) -> None:
        try:
            sample = self._data_connector.diagnostic_sample if online else None
            row = monitor.update(sample, time.time())
            with self._dbusservice as paths:
                for key, value in row.items():
                    path = pv_diagnostics.ROOT + key
                    if paths[path] != value:
                        paths[path] = value
        except Exception:
            LOG.exception("Could not refresh inverter health diagnostics")

    def _finish_meter(
        self,
        meter_data: Sample | None,
        start: float,
        due: float | None,
        result: Callable[[], Sample | None],
    ) -> None:
        try:
            snapshot = result()
            if snapshot is not None:
                self._publish_smart_meter(snapshot)
            self._update_shadow(meter_data, snapshot, start)
        except Exception:
            LOG.exception("Could not update Smart Meter diagnostics")
            self._update_shadow(meter_data, {"State": "read-error"}, start)
        finally:
            if self._probe is not None and due is not None:
                self._poll_probe(self._probe, meter_data, due)
            elif due is not None:
                self._schedule_next_update(round((due - time.monotonic()) * 1000))

    def _poll_probe(
        self, probe: power_readiness.PowerProbe, pv: Sample | None, due: float
    ) -> None:
        rating = None
        if (
            not self._poll.consecutive
            and pv
            and pv.get("/Diagnostics/DeviceStatus") in (512, 513)
            and getattr(self._data_connector, "power_sample_valid", True)
        ):
            rating = pv.get("/Ac/MaxPower")
        self._read(partial(probe.poll, rating), partial(self._finish_probe, due))

    def _finish_probe(self, due: float, result: Callable[[], Sample | None]) -> None:
        try:
            row = result()
            if row is not None:
                with self._dbusservice as service:
                    for key, value in row.items():
                        service[power_readiness.ROOT + key] = value
                self._refresh_panel(probe=row)
        except Exception:
            self._refresh_panel(probe=power_readiness.empty("error"))
            LOG.exception("Could not update power readiness diagnostics")
        finally:
            self._schedule_next_update(round((due - time.monotonic()) * 1000))

    def _update_shadow(
        self, pv: Sample | None, snapshot: Sample | None, start: float
    ) -> None:
        if self._shadow is None:
            return
        problem = "error"
        result = None
        try:
            # Bound skew from the beginning of the PV read, including retries.
            now = time.time()
            pv_time = now - (time.monotonic() - start)
            if self._poll.consecutive:
                problem = "inverter-offline"
                result = self._shadow.reset(problem)
            elif not getattr(self._data_connector, "power_sample_valid", True):
                problem = "invalid-power"
                result = self._shadow.reset(problem)
            else:
                problem = power_shadow.pv_problem(pv, pv_time, now)
                result = self._shadow.update(pv, pv_time, snapshot, now)
            if result is not None:
                self._publish_shadow(result)
        except Exception:
            problem = "error"
            LOG.exception("Could not update shadow estimates")
            try:
                self._publish_shadow(self._shadow.reset("error"))
            except Exception:
                LOG.exception("Could not clear shadow diagnostics")
        if self._victron is not None:
            try:
                self._victron.observe(start, pv, problem, result)
            except Exception:
                LOG.exception("Could not match Victron shadow sample")
                self._victron = victron_shadow.VictronShadow()
            self._refresh_victron()

    def _poll_victron(self) -> bool:
        if self._gx_reader is None:
            return False
        self._refresh_victron()
        try:
            self._gx_reader.poll(self._refresh_victron)
        except Exception:
            LOG.exception("Could not read Victron shadow inputs")
            self._gx_reader.snapshot = None
            self._refresh_victron()
        return True

    def _refresh_victron(self) -> None:
        if self._victron is None:
            return
        try:
            sample = self._gx_reader.snapshot if self._gx_reader else None
            now = time.monotonic()
            data = self._victron.evaluate(now, sample, self._settings.get("position"))
            if sample and 0 <= now - sample[0] <= victron_shadow.GX_MAX_AGE:
                # Repeated evaluations of one GX poll must use one timestamp.
                if getattr(self, "_gx_wall_sample", None) != sample[0]:
                    self._gx_wall_time = time.time() - (now - sample[0])
                    self._gx_wall_sample = sample[0]
                data["GxTimestamp"] = self._gx_wall_time
                data["LastUpdateTimestamp"] = int(self._gx_wall_time)
        except Exception:
            LOG.exception("Could not calculate Victron shadow diagnostics")
            self._victron = victron_shadow.VictronShadow()
            data = victron_shadow.empty("error")
        try:
            with self._dbusservice as service:
                for key, value in data.items():
                    service[victron_shadow.ROOT + key] = value
        except Exception:
            LOG.exception("Could not publish Victron shadow diagnostics")
            data = victron_shadow.empty("error")
        self._refresh_panel(gx=data)

    def _publish_shadow(self, result: Mapping[str, Any]) -> None:
        with self._dbusservice as s:
            for name, value in result.items():
                s[power_shadow.ROOT + name] = value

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


def _format_smart_meter(path: str, value: Any) -> str:
    if value is None:
        return "---"
    field = METER_FIELDS.get(path.removeprefix(SMART_METER_ROOT))
    if field is not None:
        if field.value.mapping:
            return field.value.mapping.get(value, str(value))
        if field.value.unit:
            return f"{value} {field.value.unit}"
    return str(value)


def _build_dbus_paths() -> dict[str, Sample]:
    paths = {}
    for path, spec in SERVICE_METRICS.items():
        path_spec = {"initial": spec["initial"]}
        formatter_key = spec.get("formatter")
        if formatter_key is not None:
            path_spec["textformat"] = FORMATTERS[formatter_key]
        paths[path] = path_spec
    return paths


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
