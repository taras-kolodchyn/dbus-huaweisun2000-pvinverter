"""Compare private GX bundles and isolated controller evidence offline."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import date
    from typing import Any
    from simulation_types import Bundle, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from venus_backup import SETTINGS, load, numeric  # noqa: E402
from venus_preflight import PATHS, STATIC, assess  # noqa: E402
from dbus_huaweisun2000_pvinverter.meter_energy import (  # noqa: E402
    MAX_DAYS,
    valid_period,
)

BASE = "v3.87"
TARGET = "v3.90-beta22"


def settings_valid(settings: Row, snap: Row, panel: Row, position: int | None) -> bool:
    def bounded(key: str, low: int, high: int) -> bool:
        n = settings[key]
        return type(n) is int and low <= n <= high

    for key in ("ModbusHost", "PhaseTypeOverride", "language", "timezone"):
        if not isinstance(settings[key], str) or not settings[key].strip():
            return False
    factor = settings["PowerCorrectionFactor"]
    pv, meter = snap.get("pv_instance"), panel.get("instance")
    return (
        settings["ModbusHost"].strip() not in ("0.0.0.0", "255.255.255.255")
        and isinstance(settings["CustomName"], str)
        and bounded("ModbusPort", 1, 65535)
        and bounded("ModbusUnit", 0, 247)
        and bounded("UpdateTimeMS", 1000, 100000)
        and numeric(factor)
        and 0.001 <= factor <= 100
        and bounded("Position", 1, 2)
        and settings["Position"] == position
        and bounded("PowerProbe", 1, 1)
        and bounded("SmartMeter", 2, 2)
        and bounded("ShadowMode", 1, 1)
        and type(pv) is int
        and 0 <= pv <= 32767
        and settings["pv_instance"] == f"pvinverter:{pv}"
        and type(meter) is int
        and 0 <= meter <= 32767
        and settings["meter_instance"] == f"switch:{meter}"
    )


def history_valid(
    history: Row | None, settings: Row, stamp: object, previous: Row | None = None
) -> bool | None:
    """Keep all baseline openings still within the driver's retention window."""
    if history is None or settings["timezone"] is None or not numeric(stamp):
        return None
    try:
        zone = ZoneInfo(settings["timezone"])
        today = datetime.fromtimestamp(stamp, zone).date()
        days = history["days"]
        if not (
            history["version"] == 1
            and valid_period(history["period"])
            and isinstance(history["source"], str)
            and history["source"].endswith(f'/{settings["ModbusUnit"]}/{zone}')
            and isinstance(days, list)
            and 0 < len(days) <= MAX_DAYS
        ):
            return False

        def day(row: Any) -> date:
            return datetime.fromtimestamp(row[0], zone).date()

        if not _valid_openings(days, today, stamp, day):
            return False
        if previous is not None:
            if previous["source"] != history["source"]:
                return False
            kept = [
                row for row in previous["days"] if (today - day(row)).days < MAX_DAYS
            ]
            if not kept or days[: len(kept)] != kept:
                return False
        return True
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        OSError,
    ):
        return False


def _valid_openings(
    days: list[list[int]], today: date, stamp: float, day: Callable[[Any], date]
) -> bool:
    last = None
    for row in days:
        if (
            not isinstance(row, list)
            or len(row) != 3
            or not all(type(n) is int and n >= 0 for n in row)
        ):
            return False
        if last and (day(row) <= day(last) or row[1] < last[1] or row[2] < last[2]):
            return False
        last = row
    if (
        last is None
        or day(last) != today
        or last[0] > stamp
        or (today - day(days[0])).days >= MAX_DAYS
    ):
        return False
    return True


def phase(
    bundle: Bundle,
    release: str,
    baseline: Bundle | None = None,
    prior: Row | None = None,
) -> Row:
    snap, settings, history = bundle
    old = baseline[0] if baseline else None
    result = assess(snap, old)
    checks = result["checks"]

    def check(key: str, value: object) -> None:
        checks[key] = "unknown" if value is None else "pass" if value else "fail"

    check("release", snap.get("venus") == release)
    _check_identity(snap, old, check)
    stamp = snap.get("captured_at")
    record = snap.get("shadow", {})
    for key, observed in (
        ("meter_fresh", snap.get("meter_time")),
        ("shadow_fresh", record.get("timestamp")),
    ):
        check(
            key,
            (
                None
                if observed is None or stamp is None
                else numeric(stamp)
                and numeric(observed)
                and 0 < observed <= stamp
                and stamp - observed <= 12
            ),
        )
    for key, expected in (("meter_type", 1), ("meter_state", "online")):
        value = snap.get(key)
        check(
            key,
            (
                None
                if value is None
                else type(value) is type(expected) and value == expected
            ),
        )
    panel = snap.get("indicators") or {}
    if not isinstance(panel, dict):
        raise ValueError("Invalid indicator evidence")
    for key in ("connected", "gx", "vrm", "matched", "readonly"):
        value = panel.get(key)
        ok = type(value) is int and value == 1 if key == "connected" else value is True
        check("panel_" + key, None if value is None else ok)
    missing_settings = sorted(k for k in SETTINGS if settings[k] is None)
    check(
        "settings",
        (
            None
            if missing_settings
            else settings_valid(settings, snap, panel, result["fields"]["Position"])
        ),
    )
    check(
        "history",
        history_valid(history, settings, stamp, baseline[2] if baseline else None),
    )
    missing, mismatches = _check_paths(snap, result, check)
    changed = []
    if baseline:
        assert old is not None
        prev = prior or old
        check(
            "sequence",
            numeric(stamp)
            and numeric(prev.get("captured_at"))
            and stamp > prev["captured_at"]
            and snap.get("boot_id") != prev.get("boot_id"),
        )
        changed = sorted(k for k in SETTINGS if settings[k] != baseline[1][k])
        check("settings_unchanged", not changed)
        if release == BASE:
            check(
                "restored_controller", snap.get("hub4control") == old.get("hub4control")
            )
    state = result["monitoring"]
    if "fail" in checks.values():
        state = "review"
    elif "unknown" in checks.values() and state == "pass":
        state = "incomplete"
    return dict(
        monitoring=state,
        checks=checks,
        missing_direct=missing,
        direct_mismatches=mismatches,
        missing_shadow=result["missing_paths"],
        changed_fields=sorted(result["changes"]),
        missing_settings=missing_settings,
        changed_settings=changed,
    )


def _check_paths(
    snap: Row, result: Row, check: Callable[[str, object], None]
) -> tuple[list[str], list[str]]:
    direct = snap.get("direct")
    if direct is not None and not isinstance(direct, dict):
        raise ValueError("Invalid D-Bus path inventory")
    missing = [
        group + path
        for k, (group, path) in PATHS.items()
        if not numeric((direct or {}).get(k))
    ]
    check("direct_paths", None if direct is None else not missing)
    mismatches = [
        k
        for k in STATIC
        if k in PATHS
        and direct is not None
        and k in direct
        and direct[k] != result["fields"][k]
    ]
    check("direct_alignment", None if direct is None else not mismatches)
    return missing, mismatches


def _check_identity(
    snap: Row, old: Row | None, check: Callable[[str, object], None]
) -> None:
    for key in ("driver", "device", "boot_id"):
        value = snap.get(key)
        if value is None or (old and old.get(key) is None):
            check(key, None)
            continue
        valid = isinstance(value, str) and bool(re.fullmatch("[0-9a-f]{64}", value))
        if old:
            same = value == old[key]
            valid = valid and (not same if key == "boot_id" else same)
        check(key, valid)


def laboratory(data: Row) -> Row:
    """Validate the fixed test matrix, including requests and modeled readback."""
    expected = {(1, 2, True), (1, 2, False), (1, 1, False), (2, 1, False)}
    evidence = []
    try:
        if data["version"] != 1 or data["indicator_lab"] is not True:
            return dict(status="review")
        for row in data["cases"]:
            mode, position, monitor = row["mode"], row["position"], row["monitor"]
            expected.remove((mode, position, monitor))
            requests = row["requests"]
            calls = row["calls_w"]
            target = 8950 if mode == 1 else 5950
            status = row["status"]
            if not (
                type(monitor) is bool
                and type(mode) is type(position) is int
                and row["build"] == TARGET
                and row["controller"] == "1.4.6"
                and row["loads"] == [2000, 3000, 4000]
                and row["seconds"] == 13
                and status["Ess/EnergyMeterInUse"] == 1
                and status["Alarms/NoGridMeter"] == 0
                and isinstance(requests, list)
                and calls == [r["watts"] for r in requests]
                and row["shadow_w"] == target
            ):
                return dict(status="review")
            if monitor:
                if requests:
                    return dict(status="review")
            elif not (
                len(requests) >= 2
                and calls[0] == target
                and status["PvPowerLimiterActive"] == 1
                and row["fallback_w"] == 30000
                and numeric(row["fallback_s"])
                and 0 < row["fallback_s"] <= 60
                and requests[0]["readback_w"] == target
                and all(
                    r["accepted"] is True
                    and r["value_type"] == "Double"
                    and numeric(r["watts"])
                    and 0 <= r["watts"] <= 30000
                    and type(r["readback_w"]) is int
                    and 0 <= r["readback_w"] <= int(r["watts"])
                    and type(r["tick"]) is int
                    and 0 <= r["tick"] <= 13
                    for r in requests
                )
                and all(a["tick"] < b["tick"] for a, b in zip(requests, requests[1:]))
            ):
                return dict(status="review")
            evidence.append(
                dict(
                    mode=mode,
                    position=position,
                    monitor=monitor,
                    calls=len(calls),
                    first_w=calls[0] if calls else None,
                    simulated_fallback_s=None if monitor else row["fallback_s"],
                )
            )
    except (TypeError, KeyError, IndexError, OverflowError):
        return dict(status="review")
    return dict(status="review") if expected else dict(status="pass", cases=evidence)


def report(
    before: Bundle | None = None,
    after: Bundle | None = None,
    rollback: Bundle | None = None,
    lab: Row | None = None,
) -> Row:
    if (after or rollback) and not before:
        raise ValueError("Post-boot comparison needs a baseline")
    stages = {}
    if before:
        stages["before"] = phase(before, BASE)
    for key, bundle, release in (
        ("after", after, TARGET),
        ("rollback", rollback, BASE),
    ):
        if not bundle:
            continue
        prior = after[0] if key == "rollback" and after else None
        current = stages[key] = phase(bundle, release, before, prior)
        current["regressions"] = sorted(
            k
            for k, v in stages["before"]["checks"].items()
            if v == "pass" and current["checks"][k] != "pass"
        )
        current["lost_paths"] = sorted(
            set(current["missing_direct"]) - set(stages["before"]["missing_direct"])
        )
    isolated = laboratory(lab) if lab is not None else dict(status="unknown")
    pending = [key for key in ("before", "after") if key not in stages]
    if isolated["status"] == "unknown":
        pending.append("lab")
    states = [s["monitoring"] for s in stages.values()] + [isolated["status"]]
    status = (
        "review"
        if "review" in states
        else "incomplete" if pending or "incomplete" in states else "pass"
    )
    return dict(
        version=1,
        baseline=BASE,
        target=TARGET,
        monitoring=status,
        missing=pending,
        stages=stages,
        lab=isolated,
        control_authorized=False,
        automatic_upgrade=False,
        manual_checks=[
            "Confirm test 42019 is finished and register restoration verified.",
            "Confirm the full Shadow recording is closed and copied off the GX.",
            "Check off-device backup, local access and v3.87 recovery.",
            "Check Vaillant data and GX/VRM phase signs after each boot.",
        ],
        rollback_plan=[
            "On regression, retain diagnostics and keep power control disabled.",
            "Verify stored v3.87 or the correct image for this GX model.",
            "Compare a new --rollback bundle against --before after reboot.",
            "Review changed settings and history manually before any restoration.",
        ],
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "rollback", "lab"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    if not (args.before or args.lab):
        parser.error("Provide --before or --lab")
    try:
        bundles = [
            load(path) if path else None
            for path in (args.before, args.after, args.rollback)
        ]
        result = report(
            bundles[0],
            bundles[1],
            bundles[2],
            lab=json.loads(args.lab.read_text()) if args.lab else None,
        )
        print(json.dumps(result, allow_nan=False, indent=2))
    except (OSError, ValueError, TypeError, ArithmeticError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
