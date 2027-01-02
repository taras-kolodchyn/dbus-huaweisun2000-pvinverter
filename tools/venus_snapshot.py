"""Explicit one-shot local GX inventory. Reads files and D-Bus only, never Modbus."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any
    from simulation_types import Row

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from capture_shadow import SERVICE, extended_samples  # noqa: E402
from venus_backup import (  # noqa: E402
    PANEL,
    SETTINGS,
    indicators,
    fingerprint,
    save,
    driver_digest,
    numeric,
)

PREFIX = "com.victronenergy."


def boot(root: Path, rc: Path, link: Path) -> tuple[bool, bool]:
    entry = root / "install.sh"
    active = False
    if rc.is_file() and rc.stat().st_mode & 0o111 and entry.is_file():
        active = any(
            line.strip() in (str(entry), "sh " + str(entry))
            for line in rc.read_text().splitlines()
        )
    run = root / "service/run"
    linked = link.is_symlink() and link.resolve() == (root / "service").resolve()
    return active, bool(linked and run.is_file() and run.stat().st_mode & 0o111)


def package_version(paths: Any) -> str | None:
    for path in paths:
        if path.is_file():
            match = re.search(
                r"^Version: (\d+\.\d+\.\d+)(?:-\S+)?$", path.read_text(), re.M
            )
            if match:
                return match[1]
    return None


def inventory(raw: Row | None, devices: list[Row]) -> Row:
    matches = [
        d.get("Connected")
        for d in devices
        if "vaillant" in str(d.get("ProductName")).lower()
        and "eebus" in str(d.get("Mgmt/Connection")).lower()
    ]
    return dict(
        vaillant=matches[0] if len(matches) == 1 else None,
        limit_present=None if raw is None else "Ac/PowerLimit" in raw,
        control_enabled=(raw or {}).get("Diagnostics/PowerReadiness/ControlEnabled"),
    )


def collect(
    bus: Any,
    root: Path,
    *,
    read_error: type[Exception],
    system_root: Path = Path("/"),
    backup_dir: Path | None = None,
) -> Row:

    names = set(bus.list_names())

    get = _reader(bus, names, read_error)

    system = PREFIX + "system"
    vebus = get(system, "/VebusService")
    bms = get(system, "/ActiveBmsService")
    units = [get(vebus, f"/Devices/{i}/ProductName") for i in range(4)]
    count = sum("quattro" in str(name).lower() for name in units)
    devices = [
        {p: get(name, "/" + p) for p in ("ProductName", "Mgmt/Connection", "Connected")}
        for name in names
        if name.startswith((PREFIX + "heatpump.", PREFIX + "eebus."))
    ]
    active, link = boot(
        root, system_root / "data/rc.local", system_root / "service" / root.name
    )
    version = (system_root / "opt/victronenergy/version").read_text().splitlines()[0]
    pkg = package_version(
        [
            system_root / d / "opkg/info/hub4control.control"
            for d in ("var/lib", "usr/lib")
        ]
    )
    result = dict(
        version=1,
        venus=version,
        hub4control=pkg,
        hub_running=PREFIX + "hub4" in names,
        dvcc=get(system, "/Control/Dvcc"),
        floor=get(system, "/Control/ActiveSocLimit"),
        quattros=count or None,
        modules=get(bms, "/System/NrOfModulesOnline"),
        autostart=active,
        service=link,
    )
    for key, path in (
        ("capacity", "BatteryCapacity"),
        ("charge", "BatteryChargeLimit"),
        ("discharge", "BatteryDischargeLimit"),
    ):
        result[key] = get(PREFIX + "settings", "/Settings/DynamicEss/" + path)
    raw = get(SERVICE, "/")
    result.update(inventory(raw, devices))
    prefix = "Diagnostics/PowerControl/"
    if raw and prefix + "Language" in raw:
        result["power_panel"] = {
            field: raw.get(prefix + field)
            for field in (
                "Language",
                "MaxPower",
                "Position",
                "Mode",
                "ShadowMode",
                "Reasons",
                "PowerControl",
                "EssControl",
                "AutoRecovery",
                "HardwareTimeout",
                "EmergencyProtection",
            )
        }
    if raw and "Diagnostics/Shadow/Victron/State" in raw:
        result["shadow"] = next(extended_samples(lambda: raw, 1))
    if backup_dir is not None:
        captured_at = time.time()
        panel = indicators(raw, get(PANEL, "/"))
        sys.path.insert(0, str(HERE.parent / "src"))
        from dbus_huaweisun2000_pvinverter.gx_plan import request_paths

        requests = request_paths(dict(Names=names, vebus=vebus, battery=bms))
        direct = {}
        for key, route in requests.items():
            value = get(*route)
            if numeric(value):
                direct[key] = value
        settings = {
            key: get(PREFIX + "settings", path) for key, path in SETTINGS.items()
        }
        result.update(
            captured_at=captured_at,
            direct=direct,
            device=fingerprint(system_root / "proc/device-tree/serial-number"),
            boot_id=fingerprint(system_root / "proc/sys/kernel/random/boot_id"),
            driver=driver_digest(root),
            indicators=panel,
            meter_state=(raw or {}).get("Diagnostics/SmartMeter/State"),
            meter_type=(raw or {}).get("Diagnostics/SmartMeter/Type"),
            meter_time=(raw or {}).get("Diagnostics/SmartMeter/LastUpdateTimestamp"),
            pv_instance=(raw or {}).get("DeviceInstance"),
        )
        save(
            backup_dir,
            result,
            settings,
            system_root / "data/dbus-huaweisun2000-meter.json",
        )
    return result


def _reader(
    bus: Any, names: set[str], read_error: type[Exception]
) -> Callable[[str | None, str], Any]:
    def get(name: str | None, path: str) -> Any:
        if (
            not isinstance(name, str)
            or name not in names
            or not name.startswith(PREFIX)
        ):
            return None
        try:
            value = bus.call_blocking(
                name, path, "com.victronenergy.BusItem", "GetValue", "", (), timeout=2
            )
            if path == "/":
                return {
                    str(k).lstrip("/"): v
                    for k, v in value.items()
                    if str(k).lstrip("/")
                    in ("Ac/PowerLimit", "Diagnostics/PowerReadiness/ControlEnabled")
                    or str(k).lstrip("/").startswith("SwitchableOutput/")
                    or isinstance(v, (str, float, int))
                }
            if isinstance(value, (str, int, float)):
                return value
        except read_error:
            pass
        return None

    return get


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-gx", action="store_true", required=True)
    parser.add_argument("--driver-dir", type=Path, default=HERE.parent)
    parser.add_argument(
        "--backup-dir", type=Path, help="Create a new private settings bundle"
    )
    args = parser.parse_args()
    import dbus

    print(
        json.dumps(
            collect(
                dbus.SystemBus(),
                args.driver_dir.resolve(),
                read_error=dbus.DBusException,
                backup_dir=args.backup_dir,
            ),
            allow_nan=False,
        )
    )
