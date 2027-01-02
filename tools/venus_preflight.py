"""Compare saved monitoring evidence offline. No GX, inverter or bus connection."""

from __future__ import annotations

import argparse
import gzip
import json
import sys
import zlib
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from house_profile import Capture  # noqa: E402
from replay_victron_shadow import inputs, number  # noqa: E402
from dbus_huaweisun2000_pvinverter import victron_reader as gx  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow  # noqa: E402

STATIC = (
    "AcInput1",
    "AcInput2",
    "Phases",
    "EssAssistant",
    "Hub4Mode",
    "GridSetpoint",
    "Mppt1/Instance",
    "Mppt2/Instance",
    "Position",
)
PATHS = {
    name: (group, path)
    for group, fields in (
        ("system", gx.SYSTEM),
        ("settings", gx.SETTINGS),
        ("battery", gx.BATTERY),
        ("vebus", gx.VEBUS),
    )
    for name, path in fields.items()
}
for i in (1, 2):
    PATHS.update({f"Mppt{i}/{k}": (f"mppt{i}", p) for k, p in gx.MPPT.items()})


def inspect(data: Row) -> Row:
    record, s = _shadow_fields(data)
    v = {k: s.get("Victron/" + k) for k in (*PATHS, "Position")}
    missing = [
        f"{group}{path}" for k, (group, path) in PATHS.items() if not number(v[k])
    ]
    checks = {}
    fields = {k: v[k] for k in STATIC}

    def check(k: str, condition: object) -> None:
        checks[k] = "unknown" if condition is None else "pass" if condition else "fail"

    def fact(k: str, predicate: Callable[..., Any]) -> None:
        value = fields[k] = data.get(k)
        check(k, None if value is None else predicate(value))

    fact("venus", lambda a: a in ("v3.87", "v3.90-beta22"))
    fact(
        "hub4control",
        lambda a: isinstance(a, str)
        and bool(a)
        and (data.get("venus") == "v3.87" or a == "1.4.6"),
    )
    for k in ("hub_running", "autostart", "service"):
        fact(k, lambda a: a is True)
    fact("limit_present", lambda a: a is False)
    for k, expected in dict(
        dvcc=1,
        quattros=3,
        modules=16,
        capacity=72.96,
        charge=14,
        discharge=16,
        vaillant=1,
        control_enabled=0,
    ).items():
        fact(k, lambda a: number(a) and abs(a - expected) < 0.0001)
    fact("floor", lambda a: number(a) and 0 <= a <= 100)
    check("paths", not missing if s else None)
    check(
        "ess",
        (
            v["Hub"] == 4
            and v["EssAssistant"] == 5
            and v["Hub4Mode"] in (1, 2)
            and v["AcInput1"] == 2
            and v["AcInput2"] == 1
            if s
            else None
        ),
    )
    check(
        "dynamic_ess",
        v["DynamicEssActive"] == 1 and v["DynamicEssError"] == 0 if s else None,
    )
    check("bms", v["BmsControl"] == v["BatteryConnected"] == 1 if s else None)
    check(
        "mppt",
        (
            v["Mppt1/Connected"] == v["Mppt2/Connected"] == 1
            and v["Mppt1/Instance"] != v["Mppt2/Instance"]
            if s
            else None
        ),
    )
    check(
        "vebus",
        (
            v["VebusConnected"] == 1 and v["Phases"] == 3 and v["ActiveInput"] == 1
            if s
            else None
        ),
    )
    for k, expected_state in (
        ("Watchdog", "healthy"),
        ("MeterState", "active"),
        ("Mode", "grid"),
    ):
        value = s.get("Victron/" + k)
        check(k, None if value is None else value == expected_state)
    _check_alignment(record, s, check)
    return dict(fields=fields, checks=checks, missing_paths=missing)


def _check_alignment(record: Row, s: Row, check: Callable[[str, object], None]) -> None:
    sample = None
    now = record.get("timestamp")
    if (
        number(now)
        and now > 0
        and type(record.get("version")) is int
        and record["version"] == 1
    ):
        try:
            sample = inputs(record)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            pass
    check(
        "huawei",
        (
            bool(sample and sample[1]["/Ac/MaxPower"] == 30000 and sample[-1] in (1, 2))
            if record
            else None
        ),
    )
    check(
        "meter",
        (
            bool(
                sample
                and sample[2]["State"] == "active"
                and s.get("Victron/State") == "grid"
            )
            if record
            else None
        ),
    )
    # Re-evaluate one snapshot. 'recovering' means it passed all checks
    # up to qualification of a second distinct pair, not a control signal.
    valid = False
    if sample and now is not None:
        stamp, pv, pair, gt, values, pos = sample
        model = VictronShadow()
        model.observe(stamp, pv, None, pair)
        row = model.evaluate(now, (gt, values), pos)
        valid = row["State"] == "recovering" and row["Mode"] == "grid"
    check("aligned", valid if record else None)


def _shadow_fields(data: Row) -> tuple[Row, Row]:
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
    ):
        raise ValueError("Expected Venus snapshot version 1")
    record = data.get("shadow", {})
    if not isinstance(record, dict):
        raise ValueError("Expected an extended Shadow record")
    s = record.get("shadow", {})
    if not isinstance(s, dict):
        raise ValueError("Invalid Shadow fields")
    return record, s


def assess(data: Row, before: Row | None = None) -> Row:
    result = inspect(data)
    c = result["checks"]
    changes = {}
    regressions = []
    if before is not None:
        older = inspect(before)
        for k, old in older["fields"].items():
            new = result["fields"][k]
            if old != new:
                changes[k] = dict(before=old, after=new)
        regressions = [
            k for k, v in older["checks"].items() if v == "pass" and c[k] != "pass"
        ]
    state = (
        "review"
        if "fail" in c.values() or set(STATIC).intersection(changes)
        else "incomplete" if "unknown" in c.values() else "pass"
    )
    return dict(
        **result,
        monitoring=state,
        control_authorized=False,
        changes=changes,
        regressions=regressions,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path)
    source.add_argument("--shadow", type=Path)
    parser.add_argument("--before", type=Path)
    args = parser.parse_args()
    try:
        if args.shadow:
            opener = gzip.open if args.shadow.suffix == ".gz" else open
            data = dict(version=1)
            with opener(args.shadow, "rt", encoding="utf-8") as f:

                def lines() -> Iterator[str]:
                    for line in f:
                        data["shadow"] = json.loads(line)
                        yield line

                profile = Capture(lines())
                for _ in profile:
                    pass
        else:
            data = json.loads(args.snapshot.read_text())
        result = assess(
            data, json.loads(args.before.read_text()) if args.before else None
        )
        if args.shadow:
            result["coverage"] = profile.report()
        print(json.dumps(result, allow_nan=False, indent=2))
    except (OSError, EOFError, ValueError, ArithmeticError, zlib.error) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
