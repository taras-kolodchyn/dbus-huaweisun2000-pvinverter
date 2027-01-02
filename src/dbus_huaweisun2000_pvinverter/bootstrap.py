"""Discover an inverter and complete its identity before publishing a service."""

from __future__ import annotations

from contextlib import ExitStack
import logging
from typing import TYPE_CHECKING

from . import config, device_identity
from .connector_modbus import ModbusDataCollector2000Delux
from .telemetry import Row
from .device_worker import DeviceWorker

if TYPE_CHECKING:
    from .lifecycle import Lifecycle
    from .settings import HuaweiSUN2000Settings

LOG = logging.getLogger(__name__)


def unconfigured(host: object) -> bool:
    return str(host).strip() in config.UNCONFIGURED_MODBUS_HOSTS


def _log_settings(settings: HuaweiSUN2000Settings) -> None:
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


def discover(
    settings: HuaweiSUN2000Settings, run: Lifecycle, stack: ExitStack
) -> tuple[ModbusDataCollector2000Delux, Row, DeviceWorker] | None:
    _log_settings(settings)
    while unconfigured(settings.get("modbus_host")):
        LOG.warning("Configure the Modbus host in the Venus OS GUI")
        run.run()
        if run.stopping:
            return None

    run.begin_startup()
    modbus = ModbusDataCollector2000Delux(
        host=settings.get("modbus_host"),
        port=settings.get("modbus_port"),
        modbus_unit=settings.get("modbus_unit"),
        power_correction_factor=settings.get("power_correction_factor"),
    )
    worker = stack.enter_context(DeviceWorker(modbus.invSun2000.disconnect))
    phase = settings.get("phase_type_override")
    while not run.stopping:
        run.startup_remaining()
        pending = worker.submit(lambda: modbus.getStaticData(phase_type_override=phase))
        data = run.wait_for(pending, "Huawei discovery")
        if run.stopping:
            break
        if data is not None and device_identity.known(
            data.get("SN"), data.get("Model")
        ):
            modbus.set_phase_type(data.get("PhaseType"))
            return modbus, data, worker
        delay = min(10.0, run.startup_remaining())
        LOG.error("Missing Modbus identity, retrying in %.1f seconds", delay)
        run.run(max(1, int(delay * 1000)))
    return None
