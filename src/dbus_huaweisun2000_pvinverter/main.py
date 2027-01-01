#!/usr/bin/env python3

"""
A class to put a simple service on the dbus, according to victron standards, with
constantly updating paths. See example usage below. It is used to generate dummy data
for other processes that rely on the dbus. See files in dbus_vebus_to_pvinverter/test
and dbus_vrm/test for other usage examples.

To change a value while testing, without stopping your dummy script and changing its
initial value, write to the dummy data via the dbus. See example.

https://github.com/victronenergy/dbus_vebus_to_pvinverter/tree/master/test
"""

import logging
import os
import platform
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Dict, Optional

from gi.repository import GLib
from dbus.mainloop.glib import DBusGMainLoop

from .connector_modbus import ModbusDataCollector2000Delux
from . import (
    meter_indicators,
    power_panel,
    power_readiness,
    power_shadow,
    victron_shadow,
)
from .victron_reader import VictronReader
from .meter_energy import MeterEnergy, STATE_FILE
from .metrics import SERVICE_METRICS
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
SMART_METER_ROOT = "/Diagnostics/SmartMeter/"


class _RuntimeNoiseFilter(logging.Filter):
    NOISY_MESSAGES = {"start update", "end update"}
    NOISY_PREFIXES = ("set /",)

    def filter(self, record):
        message = record.getMessage()
        if record.name == "root" and (
            message in self.NOISY_MESSAGES
            or any(message.startswith(prefix) for prefix in self.NOISY_PREFIXES)
        ):
            return False
        return True


def _is_missing_static_metadata(value):
    if value is None:
        return True

    if isinstance(value, str):
        return value.strip().lower() in {"", "unknown", "x", "none"}

    return False


def _normalize_product_id(model_id):
    try:
        product_id = int(float(model_id))
    except (TypeError, ValueError):
        return 0

    return product_id if product_id > 0 else 0


def _normalize_hardware_version(hardware_version, partnumber):
    if _is_missing_static_metadata(hardware_version):
        if not _is_missing_static_metadata(partnumber):
            return partnumber
    return hardware_version


class DbusSun2000Service:
    def __init__(
        self,
        servicename,
        settings,
        paths,
        data_connector,
        serialnumber="X",
        partnumber="X",
        productname="Huawei Sun2000 PV-Inverter",
        firmware_version="1.0",
        software_version="",
        hardware_version="0",
        model_id=0,
        phase_type="Unknown",
        *,
        service_factory=VeDbusService,
        timeout_add=GLib.timeout_add,
        read_executor=None,
    ):
        self._dbusservice = service_factory(servicename, register=False)
        self._settings = settings
        self._paths = paths
        self._data_connector = data_connector
        self._service_name = servicename
        self._update_interval_ms = max(int(settings.get("update_time_ms")), 100)
        self._idle_update_interval_ms = max(
            self._update_interval_ms,
            min(
                max(
                    self._update_interval_ms
                    * config.ADAPTIVE_POLLING_IDLE_INTERVAL_MULTIPLIER,
                    config.ADAPTIVE_POLLING_IDLE_MIN_UPDATE_TIME_MS,
                ),
                config.ADAPTIVE_POLLING_IDLE_MAX_UPDATE_TIME_MS,
            ),
        )
        self._offline_min_update_interval_ms = max(
            self._update_interval_ms,
            config.ADAPTIVE_POLLING_OFFLINE_MIN_UPDATE_TIME_MS,
        )
        self._offline_max_update_interval_ms = max(
            self._offline_min_update_interval_ms,
            config.ADAPTIVE_POLLING_OFFLINE_MAX_UPDATE_TIME_MS,
        )
        self._timeout_add = timeout_add
        self._failure_count = 0
        self._idle_cycle_count = 0
        self._polling_mode = "active"
        self._last_update: Optional[float] = None
        self._successful_update_count = 0
        self._failed_update_count = 0
        self._latency_samples = deque(maxlen=10)

        logging.debug(
            "%s /DeviceInstance = %d" % (servicename, settings.get_vrm_instance())
        )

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

        # Create the mandatory objects
        self._dbusservice.add_path("/Latency", None)
        self._dbusservice.add_path("/Diagnostics/PollingMode", self._polling_mode)
        self._dbusservice.add_path("/Diagnostics/SuccessCount", 0)
        self._dbusservice.add_path("/Diagnostics/FailureCount", 0)
        self._dbusservice.add_path("/Diagnostics/ConsecutiveFailures", 0)
        self._dbusservice.add_path("/Diagnostics/LatencyAverage", None)
        self._dbusservice.add_path("/Diagnostics/LastUpdateTimestamp", None)
        self._dbusservice.add_path("/Diagnostics/DeviceStatus", None)
        self._smart_meter = None
        self._indicators = None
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
        meter_mode = settings.get("smart_meter")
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
        self._dbusservice.add_path("/Role", "pvinverter")
        self._dbusservice.add_path(
            "/Position",
            settings.get("position"),
            writeable=True,
            onchangecallback=self._handlechangedvalue,
        )  # 0 = AC Input, 1 = AC-Out 1, AC-Out 2
        self._dbusservice.add_path("/Serial", serialnumber)
        self._dbusservice.add_path("/Part", partnumber)
        self._dbusservice.add_path("/ErrorCode", 0)
        self._dbusservice.add_path("/UpdateIndex", 0)
        self._dbusservice.add_path("/StatusCode", None)

        for _path, _settings in paths.items():
            self._dbusservice.add_path(
                _path,
                _settings["initial"],
                gettextcallback=_settings.get("textformat", lambda p, v: v),
                writeable=_path not in ("/Ac/StatusCode", "/Status"),
                onchangecallback=self._handlechangedvalue,
            )

        self._panel_inputs = None
        language = None
        preview = self._shadow is not None or self._probe is not None
        if preview or meter_mode == config.SMART_METER_INDICATORS:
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
        self._dbusservice.register()

        if meter_mode == config.SMART_METER_INDICATORS:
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

        # Keep the panel and the independent freshness check alive during retries.
        responsive = any(
            x is not None for x in (self._indicators, self._gx_reader, self._probe)
        )
        self._read_executor = read_executor if responsive else None
        if self._gx_reader is not None:
            self._poll_victron()
            self._timeout_add(2000, self._poll_victron)
        self._schedule_next_update(self._update_interval_ms)

    def _on_gui_language(self, language):
        self._refresh_panel(language=language)
        if self._indicators is not None:
            self._indicators.set_language(language)

    def _refresh_panel(self, **changes):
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

    def _schedule_next_update(self, delay_ms):
        self._timeout_add(max(int(delay_ms), 100), self._update)

    @staticmethod
    def _coerce_watts(value):
        try:
            return abs(float(value))
        except (TypeError, ValueError):
            return None

    def _is_idle_sample(self, meter_data: Dict[str, object]) -> bool:
        power_keys = ("/Ac/Power", "/Dc/Power", "/Yield/Power")
        observed_values = []
        for key in power_keys:
            watts = self._coerce_watts(meter_data.get(key))
            if watts is None:
                continue
            observed_values.append(watts)

        if not observed_values:
            return False

        return max(observed_values) < config.ADAPTIVE_POLLING_IDLE_POWER_THRESHOLD_W

    def _set_polling_mode(self, mode: str, delay_ms: int):
        if mode == self._polling_mode:
            return

        self._polling_mode = mode
        LOG.info(
            "Polling mode for %s changed to %s (%dms)",
            self._service_name,
            mode,
            delay_ms,
        )

    def _resolve_offline_delay_ms(self) -> int:
        return min(
            self._offline_min_update_interval_ms
            * (2 ** max(self._failure_count - 1, 0)),
            self._offline_max_update_interval_ms,
        )

    def _resolve_next_delay_ms(self, meter_data: Dict[str, object]) -> int:
        if self._is_idle_sample(meter_data):
            self._idle_cycle_count += 1
            if self._idle_cycle_count >= config.ADAPTIVE_POLLING_IDLE_CONFIRM_CYCLES:
                self._set_polling_mode("idle", self._idle_update_interval_ms)
                return self._idle_update_interval_ms
        else:
            self._idle_cycle_count = 0

        self._set_polling_mode("active", self._update_interval_ms)
        return self._update_interval_ms

    def _update_diagnostics(self, service_paths):
        service_paths["/Diagnostics/PollingMode"] = self._polling_mode
        service_paths["/Diagnostics/SuccessCount"] = self._successful_update_count
        service_paths["/Diagnostics/FailureCount"] = self._failed_update_count
        service_paths["/Diagnostics/ConsecutiveFailures"] = self._failure_count
        service_paths["/Diagnostics/LastUpdateTimestamp"] = self._last_update
        if self._latency_samples:
            service_paths["/Diagnostics/LatencyAverage"] = round(
                sum(self._latency_samples) / len(self._latency_samples),
                1,
            )
        else:
            service_paths["/Diagnostics/LatencyAverage"] = None

    def _read(self, operation, on_result):
        # Pass a callable so both paths raise read errors in the same handler.
        # D-Bus, history, language and period changes stay on the GLib thread.
        if self._read_executor is None:
            on_result(operation)
            return
        future = self._read_executor.submit(operation)
        future.add_done_callback(lambda done: GLib.idle_add(on_result, done.result))

    def _update(self):
        self._read(
            self._data_connector.getData, partial(self._finish_pv, time.monotonic())
        )
        return False

    def _finish_pv(self, start, result):
        next_delay_ms = self._update_interval_ms
        meter_data = None
        with self._dbusservice as s:

            try:
                meter_data = result()

                if meter_data is None:
                    raise RuntimeError("Modbus returned no data")

                updated_paths = 0
                for path, value in meter_data.items():
                    if path not in s:
                        LOG.debug("Ignoring unexpected datapoint %s", path)
                        continue
                    s[path] = value
                    updated_paths += 1

                # increment UpdateIndex - to show that new data is available (and wrap)
                s["/UpdateIndex"] = (s["/UpdateIndex"] + 1) % 256

                # update lastupdate vars
                self._last_update = time.time()
                latency_ms = round((time.monotonic() - start) * 1000, 1)
                self._latency_samples.append(latency_ms)
                self._successful_update_count += 1
                s["/Latency"] = latency_ms
                s["/Connected"] = 1
                if "/Ac/StatusCode" in s:
                    s["/Ac/StatusCode"] = meter_data.get("/StatusCode")
                status_message = meter_data.get("status_message")
                if status_message:
                    s["/Status"] = status_message
                else:
                    try:
                        if s["/Status"]:
                            s["/Status"] = ""
                    except KeyError:
                        pass

                if self._failure_count > 0:
                    LOG.info(
                        (
                            "Recovered %s after %d failed update(s); applied "
                            "%d datapoints in %.1fms"
                        ),
                        self._service_name,
                        self._failure_count,
                        updated_paths,
                        latency_ms,
                    )
                else:
                    LOG.debug(
                        "Updated %s with %d datapoints in %.1fms",
                        self._service_name,
                        updated_paths,
                        latency_ms,
                    )

                self._failure_count = 0
                next_delay_ms = self._resolve_next_delay_ms(meter_data)
                self._update_diagnostics(s)

            except Exception as e:
                self._failure_count += 1
                self._failed_update_count += 1
                self._idle_cycle_count = 0
                next_delay_ms = self._resolve_offline_delay_ms()
                self._set_polling_mode("offline", next_delay_ms)
                backoff_seconds = next_delay_ms / 1000.0
                s["/Connected"] = 0
                s["/StatusCode"] = None
                s["/Diagnostics/DeviceStatus"] = None
                if "/Ac/StatusCode" in s:
                    s["/Ac/StatusCode"] = None
                s["/Status"] = f"Update failed: {e}"[:80]
                self._update_diagnostics(s)
                LOG.warning(
                    "Update failed for %s (failure #%d, retry in %.1fs): %s",
                    self._service_name,
                    self._failure_count,
                    backoff_seconds,
                    e,
                )
                LOG.debug("Update traceback for %s", self._service_name, exc_info=e)

        # Commit PV first. Count meter time towards the polling interval but
        # don't start another cycle until this one has released the socket.
        if self._panel_inputs is not None:
            self._refresh_panel(
                watts=None if self._failure_count else meter_data.get("/Ac/MaxPower")
            )
        due = None
        if self._read_executor is None and self._probe is None:
            self._schedule_next_update(next_delay_ms)
        else:
            due = time.monotonic() + next_delay_ms / 1000
        if self._smart_meter is not None:
            self._read(
                partial(
                    self._smart_meter.poll, inverter_connected=self._failure_count == 0
                ),
                partial(self._finish_meter, meter_data, start, due),
            )
        elif self._probe is not None:
            self._poll_probe(meter_data, due)

    def _finish_meter(self, meter_data, start, due, result):
        try:
            snapshot = result()
            if snapshot is not None:
                self._publish_smart_meter(snapshot)
            if self._shadow is not None:
                self._update_shadow(meter_data, snapshot, start)
        except Exception:
            LOG.exception("Could not update Smart Meter diagnostics")
            if self._shadow is not None:
                self._update_shadow(meter_data, {"State": "read-error"}, start)
        finally:
            if self._probe is not None:
                self._poll_probe(meter_data, due)
            elif due is not None:
                self._schedule_next_update(round((due - time.monotonic()) * 1000))

    def _poll_probe(self, pv, due):
        rating = None
        if (
            not self._failure_count
            and pv
            and pv.get("/Diagnostics/DeviceStatus") in (512, 513)
            and getattr(self._data_connector, "power_sample_valid", True)
        ):
            rating = pv.get("/Ac/MaxPower")
        self._read(partial(self._probe.poll, rating), partial(self._finish_probe, due))

    def _finish_probe(self, due, result):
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

    def _update_shadow(self, pv, snapshot, start):
        problem = "error"
        result = None
        try:
            # Bound skew from the beginning of the PV read, including retries.
            now = time.time()
            pv_time = now - (time.monotonic() - start)
            if self._failure_count:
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

    def _poll_victron(self):
        self._refresh_victron()
        try:
            self._gx_reader.poll(self._refresh_victron)
        except Exception:
            LOG.exception("Could not read Victron shadow inputs")
            self._gx_reader.snapshot = None
            self._refresh_victron()
        return True

    def _refresh_victron(self):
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

    def _publish_shadow(self, result):
        with self._dbusservice as s:
            for name, value in result.items():
                s[power_shadow.ROOT + name] = value

    def _publish_smart_meter(self, snapshot):
        with self._dbusservice as s:
            for name, value in snapshot.items():
                s[SMART_METER_ROOT + name] = value
        if self._indicators is not None:
            try:
                self._indicators.publish(snapshot)
            except Exception:
                LOG.exception("Could not update Smart Meter indicators")

    def _handlechangedvalue(self, path, value):
        if path == "/Position":
            try:
                position = int(value)
            except (TypeError, ValueError):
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


def exit_mainloop(mainloop):
    mainloop.quit()


def _format_smart_meter(path, value):
    if value is None:
        return "---"
    field = METER_FIELDS.get(path.removeprefix(SMART_METER_ROOT))
    if field is not None:
        if field.value.mapping:
            return field.value.mapping.get(value, str(value))
        if field.value.unit:
            return f"{value} {field.value.unit}"
    return str(value)


def _format_kwh(p, v):
    if v is None:
        return None
    return str(round(v, 2)) + " kWh"


def _format_wh(p, v):
    if v is None:
        return None
    return str(round(v, 1)) + " Wh"


def _format_a(p, v):
    if v is None:
        return None
    return str(round(v, 1)) + " A"


def _format_w(p, v):
    if v is None:
        return None
    return str(round(v, 1)) + " W"


def _format_v(p, v):
    if v is None:
        return None
    return str(round(v, 1)) + " V"


def _format_hz(p, v):
    if v is None:
        return None
    return f"{v:.4f}Hz"


def _format_n(p, v):
    if isinstance(v, int):
        return f"{v:d}"
    return str(v)


FORMATTERS = {
    "a": _format_a,
    "hz": _format_hz,
    "kwh": _format_kwh,
    "n": _format_n,
    "v": _format_v,
    "w": _format_w,
    "wh": _format_wh,
}


def _build_dbus_paths():
    paths = {}
    for path, spec in SERVICE_METRICS.items():
        path_spec = {"initial": spec["initial"]}
        formatter_key = spec.get("formatter")
        if formatter_key is not None:
            path_spec["textformat"] = FORMATTERS[formatter_key]
        paths[path] = path_spec
    return paths


def _is_unconfigured_host(host):
    return str(host).strip() in config.UNCONFIGURED_MODBUS_HOSTS


def main():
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

    # Have a mainloop, so we can send/receive asynchronous calls to and from dbus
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

    # One worker for the single Modbus connection. It starts on first submit.
    reads = ThreadPoolExecutor(max_workers=1, thread_name_prefix="modbus")
    try:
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
        )

        logging.info(
            "Connected to dbus, and switching over to GLib.MainLoop() "
            "(= event based)"
        )
        mainloop = GLib.MainLoop()
        oneshot_env = os.getenv("DBUS_HUAWEISUN2000_ONESHOT")
        if oneshot_env is not None:
            try:
                timeout_ms = max(int(oneshot_env), 100)
            except ValueError:
                timeout_ms = settings.get("update_time_ms") * 2

            def stop_loop():
                logging.info(
                    "Oneshot mode active, stopping main loop after %d ms",
                    timeout_ms,
                )
                mainloop.quit()
                return False

            GLib.timeout_add(timeout_ms, stop_loop)
        mainloop.run()
    except Exception as e:
        logging.critical("Error at %s", "main", exc_info=e)
    finally:
        reads.shutdown()


if __name__ == "__main__":
    main()
