"""Bind optional read-only diagnostics to the PV service on the GLib thread."""

from __future__ import annotations

from collections.abc import Callable
import logging
import time
from typing import TYPE_CHECKING, Any

from . import (
    config,
    gx_events,
    meter_indicators,
    power_panel,
    power_readiness,
    power_shadow,
    pv_diagnostics,
    victron_shadow,
)
from .history_writer import HistoryWriter
from .meter_energy import MeterEnergy, STATE_FILE
from .poll_watchdog import Expiry
from .service_paths import (
    SMART_METER_ROOT,
    _format_smart_meter,
    _is_missing_static_metadata,
)
from .shadow_coordinator import ShadowCoordinator
from .smart_meter import SmartMeterMonitor, empty_snapshot
from .telemetry import Row as Sample
from .victron_reader import VictronReader

if TYPE_CHECKING:
    from vedbus import VeDbusService
    from .settings import HuaweiSUN2000Settings, Zone
    from .connector_modbus import ModbusDataCollector2000Delux
    from .poll_cycle import PVObservation, Invalidation

LOG = logging.getLogger(__name__)


def load_meter(
    serial: str, host: str, unit: int, zone: Zone, writer: HistoryWriter | None
) -> MeterEnergy:
    identity = host if _is_missing_static_metadata(serial) else serial
    return MeterEnergy(
        STATE_FILE, writer=writer, source=f"{identity}/{unit}/{zone}", zone=zone
    )


class Diagnostics:
    def __init__(
        self,
        bus: VeDbusService,
        settings: HuaweiSUN2000Settings,
        data_connector: ModbusDataCollector2000Delux,
        monitor: pv_diagnostics.Monitor | None,
        writer: HistoryWriter | None,
    ):
        self._dbusservice = bus
        self._settings = settings
        self._data_connector = data_connector
        self._writer = writer
        self._monitor = monitor
        meter_mode = settings.get("smart_meter")
        self._add_diagnostics(meter_mode)
        self.language = self._add_panel(meter_mode)
        if monitor is not None:
            monitor.language = self.language
            data_connector.enable_diagnostics(alarms=monitor.alarms)
            for key, initial in monitor.update(None, time.time()).items():
                bus.add_path(pv_diagnostics.ROOT + key, initial, writeable=False)
        self._storage = self._storage_row(0.0)
        for path, value in self._storage.items():
            bus.add_path(path, value, writeable=False)

    def _storage_row(
        self, lag_ms: float, recovered: int = 0, stage: str = ""
    ) -> Sample:
        if self._writer is None:
            return {}
        status = self._writer.status()
        return {
            "/Diagnostics/Poll/WatchdogCompletions": recovered,
            "/Diagnostics/Poll/LastRecoveredStage": stage,
            "/Diagnostics/Storage/State": status.state,
            "/Diagnostics/Storage/Pending": status.pending,
            "/Diagnostics/Storage/Failures": status.failures,
            "/Diagnostics/Storage/Coalesced": status.coalesced,
            "/Diagnostics/Storage/BackupRecoveries": status.recovered,
            "/Diagnostics/Storage/OldestPendingSeconds": status.oldest_seconds,
            "/Diagnostics/Storage/LastWriteMs": status.write_ms,
            "/Diagnostics/Storage/WatchdogLagMs": lag_ms,
        }

    def storage_tick(self, lag_ms: float, recovered: int, stage: str) -> None:
        row = self._storage_row(lag_ms, recovered, stage)
        if row == self._storage:
            return
        try:
            with self._dbusservice as bus:
                for path, value in row.items():
                    if self._storage.get(path) != value:
                        bus[path] = value
            self._storage = row
        except Exception:
            self._storage = {}
            LOG.exception("Could not update history storage status")

    def _add_diagnostics(self, meter_mode: int | None) -> None:
        settings = self._settings
        data_connector = self._data_connector
        self.meter = None
        self.indicators: meter_indicators.MeterIndicators | None = None
        self.shadow: ShadowCoordinator | None = None
        self._shadow_enabled = settings.get("shadow_mode") == 1
        self.reader: VictronReader | None = None
        self.probe = None
        read_range = getattr(data_connector, "read_diagnostic", None)
        if settings.get("power_probe") == 1:
            self.probe = power_readiness.PowerProbe(
                read_range or data_connector.invSun2000.read_range
            )
            for name, value in power_readiness.empty().items():
                self._dbusservice.add_path(
                    power_readiness.ROOT + name, value, writeable=False
                )
        if meter_mode in (1, config.SMART_METER_INDICATORS):
            self.meter = SmartMeterMonitor(
                read_range or data_connector.invSun2000.read_range
            )
            for name, value in empty_snapshot("waiting").items():
                self._dbusservice.add_path(
                    SMART_METER_ROOT + name,
                    value,
                    writeable=False,
                    gettextcallback=_format_smart_meter,
                )
        if self._shadow_enabled:
            self._add_shadow()

    def _add_shadow(self) -> None:
        settings = self._settings
        for key, status in gx_events.diagnostics(frozenset()).items():
            self._dbusservice.add_path(gx_events.ROOT + key, status, writeable=False)
        state = "waiting" if self.meter is not None else "meter-disabled"
        for name, value in power_shadow.empty(state).items():
            self._dbusservice.add_path(power_shadow.ROOT + name, value, writeable=False)
        for name, value in victron_shadow.empty(state).items():
            self._dbusservice.add_path(
                victron_shadow.ROOT + name, value, writeable=False
            )
        if self.meter is not None:
            bus = getattr(settings, "dbus_conn", None)
            if bus is not None and hasattr(bus, "call_async"):
                self.reader = VictronReader(bus)
            self.shadow = ShadowCoordinator(
                self._dbusservice,
                self.reader,
                lambda: settings.get("position"),
                lambda data: self.refresh_panel(gx=data),
            )

    def _add_panel(self, meter_mode: int | None) -> str | None:
        settings = self._settings
        self._panel_inputs = None
        language = None
        preview = self._shadow_enabled or self.probe is not None
        if (
            self._monitor is not None
            or preview
            or meter_mode == config.SMART_METER_INDICATORS
        ):
            watch = getattr(settings, "watch_gui_language", None)
            if watch is not None:
                language = watch(self.on_gui_language)
        if preview:
            self._panel_inputs = dict(
                language=language,
                shadow=self._shadow_enabled,
                position=settings.get("position"),
                probe=power_readiness.empty() if self.probe is not None else None,
                gx=dict(State="meter-disabled" if self.meter is None else "waiting"),
            )
            self._panel: Sample | None = power_panel.view(**self._panel_inputs)
            for name, value in self._panel.items():
                self._dbusservice.add_path(
                    power_panel.ROOT + name, value, writeable=False
                )
        return language

    def start_indicators(
        self,
        service_factory: Callable[..., VeDbusService],
        serialnumber: str,
        energy: MeterEnergy | None,
    ) -> None:
        language = self.language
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
            if energy is None:
                energy = load_meter(
                    serialnumber,
                    settings.get("modbus_host"),
                    settings.get("modbus_unit"),
                    settings.get_meter_timezone(),
                    self._writer,
                )
            self.indicators = meter_indicators.MeterIndicators(
                service, instance, energy, language=language
            )
        except Exception:
            LOG.exception("Smart Meter indicators unavailable, keeping diagnostics")

    def on_gui_language(self, language: str | None) -> None:
        if self._monitor is not None:
            self._monitor.language = language
        self.refresh_panel(language=language)
        if self.indicators is not None:
            self.indicators.set_language(language)

    def refresh_panel(self, **changes: Any) -> None:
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

    def expire(self, notice: Invalidation) -> None:
        pv_lost = notice.event is not Expiry.PAIR
        if self.shadow is not None:
            self.shadow.expire(pv_lost, notice.failed_pv)
        if self.meter is not None:
            state = "inverter-offline" if pv_lost else "offline"
            self._publish_smart_meter(empty_snapshot(state))
        if pv_lost and self.probe is not None:
            self.probe_result(power_readiness.empty("unavailable"))

    def pv_result(self, observation: PVObservation | None) -> None:
        values = observation.values if observation else None
        self.refresh_panel(watts=values.get("/Ac/MaxPower") if values else None)
        if observation is None or values:
            return
        # An invalid PV reply cannot retain estimates while the meter is pending.
        if self.shadow is not None:
            self.shadow.observe(observation, None)
        if self.probe is not None:
            self.probe.reset()
            try:
                self.probe_result(power_readiness.empty("unavailable"))
            except Exception:
                LOG.exception("Could not clear power readiness diagnostics")
                self.refresh_panel(probe=power_readiness.empty("error"))

    def meter_result(
        self, observation: PVObservation, snapshot: Sample | None, publish: bool
    ) -> None:
        if publish and snapshot is not None:
            self._publish_smart_meter(snapshot)
        # A rejected PV frame has already revoked Shadow before the meter read.
        if self.shadow is not None and observation.values:
            self.shadow.observe(observation, snapshot)

    def probe_result(self, row: Sample | None) -> None:
        if row is None:
            self.refresh_panel(probe=power_readiness.empty("error"))
            return
        with self._dbusservice as service:
            for key, value in row.items():
                service[power_readiness.ROOT + key] = value
        self.refresh_panel(probe=row)

    def poll_victron(self) -> bool:
        return self.shadow is not None and self.shadow.poll()

    def _publish_smart_meter(self, snapshot: Sample) -> None:
        with self._dbusservice as s:
            for name, value in snapshot.items():
                s[SMART_METER_ROOT + name] = value
        if self.indicators is not None:
            try:
                self.indicators.publish(snapshot)
            except Exception:
                LOG.exception("Could not update Smart Meter indicators")
