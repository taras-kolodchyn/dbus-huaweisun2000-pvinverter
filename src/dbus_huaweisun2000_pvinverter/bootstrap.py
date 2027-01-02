"""Discover an inverter and complete its identity before publishing a service."""

from __future__ import annotations

from contextlib import ExitStack
import logging
from typing import TYPE_CHECKING

from . import config
from .connector_modbus import ModbusDataCollector2000Delux
from .telemetry import Row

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
) -> tuple[ModbusDataCollector2000Delux, Row] | None:
    _log_settings(settings)
    while unconfigured(settings.get("modbus_host")):
        LOG.warning("Configure the Modbus host in the Venus OS GUI")
        run.run()
        if run.stopping:
            return None

    modbus = ModbusDataCollector2000Delux(
        host=settings.get("modbus_host"),
        port=settings.get("modbus_port"),
        modbus_unit=settings.get("modbus_unit"),
        power_correction_factor=settings.get("power_correction_factor"),
    )
    # The read executor is entered later and therefore closes first.
    stack.callback(modbus.invSun2000.disconnect)
    while not run.stopping:
        data = modbus.getStaticData(
            phase_type_override=settings.get("phase_type_override")
        )
        if data is not None:
            modbus.set_phase_type(data.get("PhaseType"))
            return modbus, data
        LOG.error("Missing static Modbus data, retrying in 10 seconds")
        run.run(10000)
    return None
