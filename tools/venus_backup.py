"""Private, create-only driver settings bundles. No restore or device interface."""

from __future__ import annotations

import json
import math
import os
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import TypeGuard
    from simulation_types import Bundle, Row

PANEL = "com.victronenergy.switch.huawei_smart_meter"
SETTINGS = {
    name: "/Settings/HuaweiSUN2000/" + name
    for name in (
        "ModbusHost",
        "ModbusPort",
        "ModbusUnit",
        "PhaseTypeOverride",
        "CustomName",
        "Position",
        "UpdateTimeMS",
        "PowerCorrectionFactor",
        "SmartMeter",
        "PowerProbe",
        "ShadowMode",
    )
}
SETTINGS.update(
    pv_instance="/Settings/Devices/HuaweiSUN2000/ClassAndVrmInstance",
    meter_instance="/Settings/Devices/HuaweiSUN2000Meter/ClassAndVrmInstance",
    language="/Settings/Gui/Language",
    timezone="/Settings/System/TimeZone",
)
FILES = ("snapshot.json", "settings.json", "meter.json")


def numeric(value: object) -> TypeGuard[float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def indicators(raw: Row | None, panel: Row | None) -> Row | None:
    """Check both display routes against one meter poll, retaining no labels."""
    if not panel:
        return None
    flags = {}
    values: dict[str, float] = {}
    for key, value in panel.items():
        if key.startswith("GenericInput/") and key.endswith("/Settings/ShowUIInput"):
            flags[key.split("/")[1]] = value
    local = {"1", "2", "3", "4", "5", "6", "7", "8"}
    remote = {"11", "12", "13", "14", "5", "6", "7", "18"}
    visible = {}
    for side, bit, expected in (("gx", 2, local), ("vrm", 4, remote)):
        shown = {k for k, v in flags.items() if isinstance(v, int) and v & bit}
        visible[side] = shown in (expected, expected | {"9"})
        for index in shown:
            prefix = f"GenericInput/{index}/"
            reading = panel.get(prefix + "Value")
            if panel.get(prefix + "Status") != 0 or not numeric(reading):
                visible[side] = False
            else:
                values[index] = reading
    matched = None
    if raw and all(visible.values()):
        matched = True
        for i, field in enumerate(("Power", "L1/Power", "L2/Power", "L3/Power"), 1):
            watts = raw.get("Diagnostics/SmartMeter/" + field)
            if (
                not numeric(watts)
                or -watts != values[str(i)]
                or -watts != values[str(i + 10)]
            ):
                matched = False
        matched = (
            matched
            and raw.get("Diagnostics/SmartMeter/Frequency") == values["7"]
            and min(values["5"], values["6"]) >= 0
            and abs(values["5"] - values["6"] - values["8"]) < 0.011
            and values["8"] == values["18"]
        )
    return dict(
        connected=panel.get("Connected"),
        instance=panel.get("DeviceInstance"),
        readonly=not any(k.startswith("SwitchableOutput/") for k in panel),
        **visible,
        matched=matched,
    )


def fingerprint(path: Path) -> str | None:
    try:
        data = path.read_bytes().strip(b"\x00 \n\r")
    except OSError:
        return None
    return sha256(data).hexdigest() if data else None


def driver_digest(root: Path) -> str | None:
    """Fingerprint the installed Python files and service entry points."""
    source = root / "src/dbus_huaweisun2000_pvinverter"
    if not (source / "main.py").is_file():
        return None
    digest = sha256()
    entries = [root / name for name in ("install.sh", "service/run", "service/log/run")]
    try:
        for path in entries + sorted(source.rglob("*.py")):
            digest.update(str(path.relative_to(root)).encode() + b"\0")
            digest.update(sha256(path.read_bytes()).digest())
    except OSError:
        return None
    return digest.hexdigest()


def _write(path: Path, data: bytes) -> None:
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as f:
        f.write(data)


def save(directory: Path, snapshot: Row, settings: Row, history: Path) -> None:
    """Write a new 0700 directory. A missing manifest indicates an incomplete copy."""
    if set(settings) != set(SETTINGS):
        raise ValueError("Unexpected driver settings list")
    if history.is_symlink():
        raise ValueError("Meter history must be a regular file")
    data = history.read_bytes() if history.is_file() else b"null"
    json.loads(data)
    directory.mkdir(mode=0o700)
    manifest = {}
    for name, payload in zip(
        FILES,
        (
            json.dumps(snapshot, allow_nan=False, indent=2).encode(),
            json.dumps(settings, allow_nan=False, indent=2).encode(),
            data,
        ),
    ):
        _write(directory / name, payload)
        manifest[name] = sha256(payload).hexdigest()
    _write(
        directory / "manifest.json",
        json.dumps(dict(version=1, sha256=manifest), indent=2).encode(),
    )


def load(directory: Path) -> Bundle:
    """Use only known filenames, never a path supplied by the manifest."""
    if Path(directory).is_symlink():
        raise ValueError("Unexpected directory link")

    def read(name: str) -> bytes:
        path = Path(directory) / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Missing or invalid bundle file {name}")
        return path.read_bytes()

    manifest = json.loads(read("manifest.json"))
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != 1
        or not isinstance(manifest.get("sha256"), dict)
        or set(manifest["sha256"]) != set(FILES)
    ):
        raise ValueError("Invalid backup manifest")
    result = []
    for name in FILES:
        payload = read(name)
        if sha256(payload).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"Checksum mismatch for {name}")
        result.append(json.loads(payload))
    if not isinstance(result[1], dict) or set(result[1]) != set(SETTINGS):
        raise ValueError("Invalid settings backup")
    return tuple(result)
