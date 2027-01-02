"""Read-only Power Control preview. No settings, commands or transport."""

from __future__ import annotations

from collections.abc import Iterator

from .telemetry import Row
from .meter_indicators import gui_language as gui_language

ROOT = "/Diagnostics/PowerControl/"
POSITIONS = {0: "AC-In 1", 1: "AC-Out", 2: "AC-In 2"}
MODES = {1: "Total", 2: "PerPhase", 3: "External"}
FIXED = ("read-only", "timeout-unverified", "protection-unverified")
PROBE = ("scheduling-disabled", "no-expiry", "expiry-over-60s", "existing-limit")
MESSAGES = {
    "read-only": (
        "This driver cannot send power commands.",
        "Запис ліміту потужності вимкнено.",
    ),
    "timeout-unverified": (
        "Timer 42019 has not been verified.",
        "Дію таймера 42019 не підтверджено.",
    ),
    "protection-unverified": (
        "Emergency protection has not been verified.",
        "Аварійний захист не перевірено.",
    ),
    "invalid-power": (
        "Inverter power rating unavailable.",
        "Немає даних про потужність інвертора.",
    ),
    "position-changed": (
        "PV position is missing or inconsistent.",
        "Невідома або неузгоджена точка підключення.",
    ),
    "shadow-disabled": ("Shadow Mode is off.", "Shadow Mode вимкнено."),
    "meter-disabled": ("Meter monitoring is off.", "Моніторинг лічильника вимкнено."),
    "meter-unavailable": (
        "No fresh meter reading.",
        "Немає свіжих показів лічильника.",
    ),
    "inverter-lost": ("Inverter readings lost.", "Втрачено дані інвертора."),
    "idle": ("No PV generation.", "Генерації немає."),
    "recovering": ("Waiting for fresh samples.", "Очікуємо нові виміри."),
    "signal-coverage": (
        "Missing GX signal subscriptions.",
        "Бракує підписок на сигнали GX.",
    ),
    "gx-unavailable": (
        "GX data missing or inconsistent.",
        "Дані GX відсутні або неузгоджені.",
    ),
    "ess-unavailable": ("Check ESS mode and status.", "Перевірте режим і стан ESS."),
    "invalid-bms-mppt-or-phases": (
        "Check BMS, MPPT and phase readings.",
        "Перевірте дані BMS, MPPT та окремих фаз.",
    ),
    "invalid-grid-or-battery-power": (
        "Check the grid setpoint and battery power.",
        "Перевірте задану потужність мережі й покази батареї.",
    ),
    "unknown-source-or-topology": (
        "GX and VE.Bus cannot confirm the active AC source.",
        "GX і VE.Bus не підтвердили активне джерело живлення.",
    ),
    "dynamic-ess-error": (
        "Dynamic ESS status is missing or reports an error.",
        "Статус Dynamic ESS відсутній або вказує на помилку.",
    ),
    "separate-input": (
        "PV is outside the active AC bus.",
        "Інвертор поза активною шиною AC.",
    ),
    "generator": ("Generator supply is active.", "Живлення від генератора."),
    "island": ("System is off grid.", "Система працює автономно."),
    "probe-off": ("Register diagnostics are off.", "Діагностику регістрів вимкнено."),
    "probe-incomplete": (
        "Register checks incomplete.",
        "Немає повних даних про регістри.",
    ),
    "scheduling-disabled": (
        "Scheduling disabled at 42014.",
        "Керування через 42014 вимкнено.",
    ),
    "no-expiry": ("Timer 42019 is set to zero.", "Таймер 42019 встановлено на нуль."),
    "expiry-over-60s": ("Timer 42019 exceeds 60 s.", "Таймер 42019 перевищує 60 с."),
    "existing-limit": (
        "An existing limit was detected.",
        "Виявлено чинне обмеження потужності.",
    ),
    "conflict": ("Control conflict detected.", "Конфлікт керування."),
    "unknown": ("Incomplete diagnostics.", "Діагностика неповна."),
}


def message(code: str, language: str) -> str:
    return MESSAGES[code][int(language == "uk")]


def rating(value: object) -> int | None:
    if (
        (type(value) is float or type(value) is int)
        and 1 <= value < 2**31 - 1
        and int(value) == value
    ):
        return int(value)
    return None


def _gx_reasons(gx: Row, mode: str, position: int | None) -> Iterator[str]:
    state = gx.get("State")
    detail = gx.get("Reason")
    if gx.get("Position", position) != position:
        yield "position-changed"
    if gx.get("Mode") in ("island", "generator"):
        yield gx["Mode"]
    if state in ("gx-unavailable", "ess-unavailable") and detail in (
        "signal-coverage",
        "invalid-bms-mppt-or-phases",
        "invalid-grid-or-battery-power",
        "dynamic-ess-error",
        "unknown-source-or-topology",
    ):
        yield detail
        return
    if state in (
        "meter-disabled",
        "inverter-lost",
        "idle",
        "island",
        "generator",
        "recovering",
        "separate-input",
        "ess-unavailable",
    ):
        yield state
    elif state == "meter-lost":
        yield "meter-unavailable"
    elif state == "grid":
        if gx.get("Mode") != "grid" or gx.get("Watchdog") != "healthy":
            yield "gx-unavailable"
        if gx.get("MeterState") != "active":
            yield "meter-unavailable"
        if mode not in ("Total", "PerPhase"):
            yield "ess-unavailable"
    else:
        yield "gx-unavailable"


def _probe_reasons(probe: Row | None) -> Iterator[str]:
    if probe is None:
        yield "probe-off"
        return
    if probe.get("State") not in ("blocked", "unverified"):
        yield "probe-incomplete"
        return
    reasons = probe.get("Reasons")
    for code in reasons.split(",") if isinstance(reasons, str) else ("",):
        if code in PROBE:
            yield code
        elif code not in (
            "write-unverified",
            "fallback-unverified",
            "42143-mapping-unverified",
        ):
            yield "probe-incomplete"


def view(
    *,
    shadow: bool,
    position: int | None,
    watts: object = None,
    language: str | None = None,
    gx: Row | None = None,
    probe: Row | None = None,
) -> Row:
    """Report observed inputs separately from the fixed driver capabilities."""
    language = gui_language(language)
    maximum = rating(watts)
    position = (
        int(position)
        if isinstance(position, int)
        and not isinstance(position, bool)
        and position in POSITIONS
        else None
    )
    gx = gx or {}
    hub = gx.get("Hub4Mode") if shadow else None
    mode = MODES.get(hub, "unknown") if type(hub) is int else "unknown"
    reasons = list(FIXED)
    if maximum is None:
        reasons.append("invalid-power")
    if position is None:
        reasons.append("position-changed")
    if shadow:
        reasons.extend(_gx_reasons(gx, mode, position))
    else:
        reasons.append("shadow-disabled")
    reasons.extend(_probe_reasons(probe))
    codes = tuple(dict.fromkeys(reasons))
    return dict(
        PowerControl=0,
        ShadowMode=int(shadow is True),
        EssControl=0,
        AutoRecovery=0,
        HardwareTimeout="unverified",
        EmergencyProtection="unverified",
        MaxPower=maximum,
        Position=position,
        Mode=mode,
        Language=language,
        Reasons=",".join(codes),
        Blockers=" ".join(message(code, language) for code in codes),
    )
