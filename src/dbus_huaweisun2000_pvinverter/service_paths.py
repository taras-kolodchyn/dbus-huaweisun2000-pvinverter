"""D-Bus identity, initial measurement paths and display formatting."""

from __future__ import annotations

import platform
from collections.abc import Callable, Mapping
from typing import Any, TYPE_CHECKING

from .telemetry import Row as Sample
from .smart_meter import FIELDS as METER_FIELDS
from .formatters import FORMATTERS
from .metrics import LIVE_METRICS, SERVICE_METRICS
from .polling import PollState

if TYPE_CHECKING:
    from vedbus import VeDbusService
    from .settings import HuaweiSUN2000Settings

SMART_METER_ROOT = "/Diagnostics/SmartMeter/"
Changed = Callable[[str, Any], bool]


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


def add_identity(
    service: VeDbusService,
    settings: HuaweiSUN2000Settings,
    changed: Changed,
    process: str,
    serialnumber: str,
    partnumber: str,
    productname: str,
    firmware_version: str,
    software_version: str,
    hardware_version: str | None,
    model_id: int,
    phase_type: str,
) -> None:
    # Create the management objects, as specified in the ccgx dbus-api document
    service.add_path("/Mgmt/ProcessName", process)
    service.add_path(
        "/Mgmt/ProcessVersion",
        "Unknown version, and running on Python " + platform.python_version(),
    )
    service.add_path("/Mgmt/Connection", "Internal Modbus TCP/UDP")

    # Create the mandatory objects
    service.add_path("/DeviceInstance", settings.get_vrm_instance())
    service.add_path("/ProductId", _normalize_product_id(model_id))
    service.add_path("/ModelID", model_id)
    service.add_path("/ProductName", productname)
    service.add_path(
        "/CustomName",
        settings.get("custom_name"),
        writeable=True,
        onchangecallback=changed,
    )
    service.add_path("/FirmwareVersion", firmware_version)
    service.add_path("/Info/SoftwareVersion", software_version)
    service.add_path(
        "/HardwareVersion",
        _normalize_hardware_version(hardware_version, partnumber),
    )
    service.add_path("/Info/PhaseType", phase_type)
    service.add_path("/Connected", 0, writeable=True)

    service.add_path("/Role", "pvinverter")
    service.add_path(
        "/Position",
        settings.get("position"),
        writeable=True,
        onchangecallback=changed,
    )  # 0 = AC-In 1, 1 = AC-Out, 2 = AC-In 2
    service.add_path("/Serial", serialnumber)
    service.add_path("/Part", partnumber)
    service.add_path("/ErrorCode", 0)
    service.add_path("/StatusCode", None)


def add_measurements(
    service: VeDbusService,
    poll: PollState,
    changed: Changed,
    paths: Mapping[str, Sample],
) -> None:
    service.add_path("/Latency", None)
    service.add_path("/Diagnostics/DeviceStatus", None)
    for path, initial in poll.diagnostics().items():
        service.add_path(path, initial)
    for _path, _settings in paths.items():
        service.add_path(
            _path,
            _settings["initial"],
            gettextcallback=_settings.get("textformat", lambda p, v: v),
            writeable=_path not in ("/Ac/StatusCode", "/Status"),
            onchangecallback=changed,
        )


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
        path_spec: Sample = {
            "initial": None if path in LIVE_METRICS else spec["initial"]
        }
        formatter_key = spec.get("formatter")
        if formatter_key is not None:
            path_spec["textformat"] = FORMATTERS[formatter_key]
        paths[path] = path_spec
    return paths
