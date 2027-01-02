"""Render the Power Control diagnostics as an offline, read-only HTML preview."""

from __future__ import annotations

import argparse
import json
import sys
from html import escape
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from simulation_types import Row

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
from dbus_huaweisun2000_pvinverter import power_panel as panel  # noqa: E402


def demo(language: str) -> Row:
    row = panel.view(
        language=language,
        watts=30000,
        position=2,
        shadow=True,
        gx=dict(
            State="grid",
            Mode="grid",
            Hub4Mode=1,
            Watchdog="healthy",
            MeterState="active",
            Position=2,
        ),
        probe=dict(State="unverified", Reasons="write-unverified,fallback-unverified"),
    )
    return dict(version=1, power_panel=row, limit_present=False, control_enabled=0)


def reason_codes(data: Row, row: Row) -> Sequence[str]:
    # The report describes the driver's capabilities. Never trust capability
    # claims, free text or translations supplied by a saved file.
    codes = list(panel.FIXED)
    if (
        data.get("limit_present") is True
        or data.get("control_enabled") not in (None, 0)
        or any(row.get(k) != 0 for k in ("PowerControl", "EssControl", "AutoRecovery"))
        or any(
            row.get(k) != "unverified"
            for k in ("HardwareTimeout", "EmergencyProtection")
        )
    ):
        codes.append("conflict")
    if data.get("limit_present") is not False:
        codes.append("unknown")
    reasons = row.get("Reasons")
    for code in reasons.split(",") if isinstance(reasons, str) else ("",):
        codes.append(code if code in panel.MESSAGES else "unknown")
    return list(dict.fromkeys(codes))


def render(data: Row, *, demonstration: bool = False) -> str:
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
        or not isinstance(data.get("power_panel"), dict)
    ):
        raise ValueError(
            "Expected a v1 Venus snapshot containing power_panel diagnostics"
        )
    row = data["power_panel"]
    language = panel.gui_language(row.get("Language"))

    def tr(en: str, uk: str) -> str:
        return uk if language == "uk" else en

    missing = tr("Unknown", "Невідомо")
    maximum = panel.rating(row.get("MaxPower"))
    watts = f"{maximum:,}".replace(",", " ") + tr(" W", " Вт") if maximum else missing
    position = row.get("Position")
    location = (
        panel.POSITIONS.get(position, missing) if type(position) is int else missing
    )
    mode = row.get("Mode")
    mode = mode if mode in panel.MODES.values() else missing
    if mode == "PerPhase":
        mode = "Per Phase"
    shadow = row.get("ShadowMode")
    enabled = tr("Enabled", "Увімкнено")
    disabled = tr("Disabled", "Вимкнено")
    unknown = tr("Unverified", "Не перевірено")
    observation = (
        {0: disabled, 1: enabled}.get(shadow, missing)
        if type(shadow) is int
        else missing
    )
    codes = reason_codes(data, row)
    rows = [
        (tr("Power control", "Керування потужністю"), disabled),
        (tr("Shadow Mode", "Тіньовий режим"), observation),
        (tr("ESS control of Huawei", "Керування Huawei через ESS"), disabled),
        (tr("Automatic recovery", "Автоматичне відновлення"), disabled),
        (tr("Hardware timeout", "Апаратний таймер"), unknown),
        (tr("Emergency protection", "Аварійний захист"), unknown),
    ]

    def status(label: str, value: str) -> str:
        colour = "on" if value == enabled else "off" if value == disabled else "check"
        return f'<div><dt>{label}</dt><dd class="{colour}">{value}</dd></div>'

    return Template(
        (HERE / "venus_control_panel.html").read_text(encoding="utf-8")
    ).substitute(
        lang=language,
        target=tr("For Venus OS 3.90", "Для Venus OS 3.90"),
        title=tr("Power control", "Керування потужністю"),
        source=(
            tr("Demo", "Демонстрація")
            if demonstration
            else tr("Saved snapshot", "Збережений знімок")
        ),
        lock=tr("Read only", "Лише читання"),
        rating=tr("Huawei max. power", "Макс. потужність Huawei"),
        watts=watts,
        position=tr("PV connection", "Підключення PV"),
        location=location,
        mode=tr("ESS phase mode", "Режим фаз ESS"),
        phase=mode,
        settings=tr("Driver capabilities", "Можливості драйвера"),
        rows="".join(status(*pair) for pair in rows),
        why=tr("Why control is blocked", "Чому керування заблоковано"),
        reasons="".join(
            f"<li>{escape(panel.message(c, language))}</li>" for c in codes
        ),
        details=tr("Diagnostic codes", "Коди діагностики"),
        codes=escape(" · ".join(codes)),
        note=(
            tr(
                "Sample data. No connection to the inverter.",
                "Приклад без підключення до інвертора.",
            )
            if demonstration
            else tr(
                "Values at capture time. No live connection.",
                "Значення на момент знімка. Дані не оновлюються.",
            )
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", choices=("uk", "en"))
    source.add_argument("--snapshot", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        data = (
            demo(args.demo)
            if args.demo
            else json.loads(args.snapshot.read_text(encoding="utf-8"))
        )
        html = render(data, demonstration=bool(args.demo))
        with args.output.open("x", encoding="utf-8") as out:
            out.write(html)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
