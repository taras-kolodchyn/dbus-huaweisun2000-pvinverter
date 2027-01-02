"""Offline evidence checks for the three-attempt 90 s SUN2000 trial."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from analyze_ess_trial import Trial
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze_ess_trial import (  # noqa: E402
    REGISTERS,
    EvidenceError,
    number,
    read_events,
    read_object,
    read_trial,
    require,
    timer_restoration,
)

LEGS = ("T", "T2", "T3")
SETUP = {"T.plan", "T.42014", "T.42019", "T.restored"}
SKIPS = {"preflight skip": 12, "weather restored": 13}


def log_rows(folder: Path, issues: list[str]) -> list[Row]:
    rows = read_events(folder / "controller.log", issues)
    if (
        not rows
        or not all(number(r.get("utc")) for r in rows)
        or any(b["utc"] < a["utc"] for a, b in zip(rows, rows[1:]))
    ):
        issues.append("Missing events or invalid chronology")
    return rows


def weather(
    folder: Path, leg: str, plan: Row, marker: Row, rows: list[Row], summary: Row
) -> None:
    proof = read_object(folder / "T.retry", [])
    digests = {
        f[2:]: hashlib.sha256((folder / f).read_bytes()).hexdigest() for f in SETUP
    }
    require(
        proof == dict(reason="sunlight", attempt=leg, sha256=digests),
        "Weather receipt mismatch",
    )
    writes = [r for r in rows if "written" in r]
    require(
        [(r["written"], r["value"]) for r in writes]
        == [(42014, 1), (42019, 90), (42019, 0), (42014, 0)],
        "Unexpected weather setup or recovery",
    )
    previous = plan["utc"]
    for row in writes[:2]:
        intent = read_object(folder / f"T.{row['written']}", [])
        require(
            intent["addr"] == row["written"]
            and intent["value"] == row["value"]
            and previous <= intent["utc"] <= row["utc"],
            "Setup intent mismatch",
        )
        previous = row["utc"]
    (ready,) = [r for r in rows if "prelimit" in r]
    baseline = plan["baseline"]
    require(
        ready.get("attempt") == leg
        and ready["baseline"] == baseline
        and ready["target"] == plan["target"] == (9 * baseline + 9) // 10
        and ready["readback"] == {**REGISTERS, "42014": 1, "42019": 90}
        and 1000 <= baseline <= 15000
        and 1000 <= ready["prelimit"] <= 15000
        and abs(ready["prelimit"] - baseline) > 0.02 * baseline,
        "Missing sunlight change",
    )
    (rollback,) = [r for r in rows if "rollback_snapshot" in r]
    require(
        rollback["rollback_snapshot"] == ready["readback"]
        and previous <= ready["utc"] <= rollback["utc"],
        "Invalid weather rollback",
    )
    previous = rollback["utc"]
    state = ready["readback"].copy()
    intents = [r for r in rows if "rollback_intent" in r]
    require(len(intents) == 2, "Missing rollback intents")
    for reset, intent in zip(writes[2:], intents):
        k = str(reset["written"])
        require(
            intent["rollback_intent"] == reset["written"]
            and intent["before"] == state
            and intent["old"] == state[k]
            and previous <= intent["utc"] <= reset["utc"],
            "Rollback intent mismatch",
        )
        previous = reset["utc"]
        state[k] = 0
    checks = [r for r in rows if "checked_originals" in r]
    require(
        len(checks) == 3
        and previous <= checks[0]["utc"]
        and timer_restoration(plan, marker, {}, rows, summary)["registers_restored"]
        and not any("restore_error" in r for r in rows)
        and any(
            r.get("skipped") == "changed sunlight"
            and r.get("leg") == leg
            and r.get("restoration_verified") is True
            and r["utc"] >= marker["utc"]
            for r in rows
        ),
        "Unverified weather restoration",
    )


def stable(values: Sequence[float]) -> bool:
    require(len(values) == 7 and all(number(w) for w in values), "Incomplete preflight")
    return (
        1000 <= min(values)
        and max(values) <= 15000
        and max(values) - min(values) <= 0.03 * sorted(values)[3]
    )


def verify_trigger(row: Row, leg: str) -> None:
    stamps, values = zip(*row["values"])
    require(
        row.get("stable") == leg
        and stable(values)
        and all(number(t) and 0 < t <= row["utc"] for t in stamps)
        and stamps[-1] - stamps[0] >= 6
        and all(0 < b - a <= 10 for a, b in zip(stamps, stamps[1:])),
        "Missing stable generation before handoff",
    )


def inspect_attempt(
    folder: Path, leg: str, rows: list[Row], summary: Row
) -> tuple[str, str | None]:
    files = {f.name for f in folder.glob("T.*")}
    state = summary["state"]
    require(
        rows[0].get("entering") is True
        and rows[0].get("attempt") == leg
        and sum("entering" in r for r in rows) == 1
        and [r.get("leg") for r in rows if r.get("worker") == "test"] == [leg]
        and rows[-1].get("monitor") is True
        and rows[-1].get("meter") == "online"
        and rows[-1]["updates"] >= 2
        and rows[-1]["utc"] <= summary["utc"]
        and summary["pending"] == [],
        "Incomplete attempt or monitor restart",
    )
    baselines = [r for r in rows if "samples_W" in r]
    if state == "preflight skip":
        require(
            not files
            and not any("written" in e or "rollback_intent" in e for e in rows)
            and summary["restored"] == [],
            "Unexpected setup before skip",
        )
        if any(
            r.get("skipped") == "unstable irradiance" and r.get("leg") == leg
            for r in rows
        ):
            (reading,) = baselines
            require(
                reading["leg"] == leg and not stable(reading["samples_W"]),
                "Missing unstable generation evidence",
            )
            return "unstable-irradiance", None
        require(any("before_plan_error" in r for r in rows), "Missing preflight reason")
        return "communication-before-plan", None
    require(state in ("weather restored", "completed"), "Incomplete trial")
    extra = {"T.retry"} if state == "weather restored" else {"T.result", "T.40126"}
    require(files == SETUP | extra, "Unexpected attempt files")
    plan = read_object(folder / "T.plan", [])
    marker = read_object(folder / "T.restored", [])
    (reading,) = baselines
    require(
        reading["leg"] == leg
        and stable(reading["samples_W"])
        and sorted(reading["samples_W"])[3] == plan["baseline"]
        and reading["utc"] <= plan["utc"],
        "Invalid direct generation baseline",
    )
    require(
        all(r.get("attempt") == leg for r in rows if "prelimit" in r or "restored" in r)
        and all(number(r.get("ack_s")) for r in rows if "written" in r),
        "Mismatched attempt or write timing",
    )
    require(
        plan["attempt"] == marker["attempt"] == leg
        and plan["leg"] == "T"
        and plan["timer_s"] == 90
        and plan["speed"] == 500
        and plan["serial"]
        and rows[0]["utc"] <= plan["utc"] <= marker["utc"] <= rows[-1]["utc"],
        "Mismatched attempt or plan",
    )
    if state == "weather restored":
        weather(folder, leg, plan, marker, rows, summary)
        return "sunlight", plan["serial"]
    require(summary["measured"] == leg, "Mismatched measured leg")
    return "measured", plan["serial"]


def validate_day(
    root: Path, events: list[Row], summary: Row, report: Row
) -> Trial | None:
    issues: list[str] = report["issues"]
    folders = sorted(root.glob("attempt-*"))
    legs = LEGS[: len(folders)]
    require(
        [p.name for p in folders] == [f"attempt-{i+1}" for i in range(len(legs))]
        and all(p.is_dir() and not p.is_symlink() for p in folders)
        and not any(root.glob("T.*"))
        and summary["attempts"] == list(legs),
        "Missing, mixed or unexpected attempts",
    )
    require(
        [r["final"] for r in events if "final" in r] == [summary]
        and events[-1].get("final") == summary
        and events[-1]["utc"] >= summary["utc"],
        "Root summary and final event disagree",
    )
    starts = [i for i, r in enumerate(events) if "entering" in r]
    require(len(starts) == len(folders), "Extra or missing handoff")
    restored = []
    measured = None
    identity = None
    owned: set[int] = set()
    last_close = None
    for index, (folder, leg, start) in enumerate(zip(folders, legs, starts)):
        entry: Row = dict(leg=leg, reason="unverified", registers_restored=None)
        report["attempts"].append(entry)
        try:
            rows = log_rows(folder, issues)
            local = read_object(folder / "summary.json", issues)
            end = start + len(rows)
            require(
                rows and events[start:end] == rows, "Attempt and parent logs disagree"
            )
            owned.update(range(start, end))
            require(
                start > 0 and "stable" in events[start - 1], "Missing handoff trigger"
            )
            verify_trigger(events[start - 1], leg)
            require(
                last_close is None or events[start - 1]["utc"] - last_close >= 65,
                "Missing cooldown between attempts",
            )
            reason, serial = inspect_attempt(folder, leg, rows, local)
            if serial:
                require(identity is None or serial == identity, "Device changed")
                identity = serial
            if reason == "measured":
                require(
                    index == len(legs) - 1
                    and summary["state"] == "completed"
                    and summary["measured"] == leg
                    and summary["result"] == local["result"],
                    "Cap repeated or measurement summary mismatch",
                )
                measured = read_trial(folder)
                issues.extend(measured.report["issues"])
                entry["registers_restored"] = measured.report["legs"]["T"][
                    "registers_restored"
                ]
            else:
                code = SKIPS[local["state"]]
                skip = events[end]
                require(
                    skip.get("attempt") == leg
                    and skip.get("code") == code
                    and skip.get("skip") == local["state"]
                    and skip["utc"] >= local["utc"],
                    "Parent skip reason mismatch",
                )
                if index + 1 < len(legs):
                    receipt = read_object(folder / "closed.json", issues)
                    require(
                        receipt["attempt"] == leg
                        and receipt["code"] == code
                        and skip["utc"] <= receipt["utc"],
                        "Missing closure receipt",
                    )
                    last_close = receipt["utc"]
                if reason == "sunlight":
                    entry["registers_restored"] = True
            if entry["registers_restored"]:
                restored.append(leg)
            entry.update(
                reason=reason, start_utc=rows[0]["utc"], end_utc=rows[-1]["utc"]
            )
        except EvidenceError as e:
            issues.append(f"{leg} {e}")
        except (OSError, TypeError, KeyError, ValueError, IndexError, OverflowError):
            issues.append(f"{leg} incomplete attempt evidence")
    require(
        not any(
            i not in owned and ("written" in r or "rollback_intent" in r)
            for i, r in enumerate(events)
        ),
        "Operations outside a verified attempt",
    )
    require(
        not issues and summary["pending"] == [] and summary["restored"] == restored,
        "Recovery chain incomplete",
    )
    _verify_outcome(summary, measured, report, len(legs))
    report["registers_restored"] = True if restored else None
    return measured


def _verify_outcome(
    summary: Row, measured: Trial | None, report: Row, attempts: int
) -> None:
    if measured is None:
        require(
            summary["state"]
            in ("no qualifying generation", "attempts exhausted without cap")
            and (summary["state"] != "attempts exhausted without cap" or attempts == 3)
            and report["cap_intents"] == report["cap_writes"] == 0,
            "No verified measurement",
        )
    else:
        require(report["cap_intents"] == report["cap_writes"] == 1, "Expected one cap")


def measurement(trial: Trial, report: Row, blocks: bool) -> None:
    stats = trial.report["legs"]["T"]
    result = trial.results["T"]
    writes = [r for r in trial.events if "written" in r]
    origin = writes[2]["utc"] - writes[2]["ack_s"]
    durations = sorted((b - a) * 1000 for a, b, _ in result["limits"])
    if blocks:
        report["limit_block_ms"] = dict(
            count=len(durations),
            p50=round(durations[(len(durations) - 1) // 2], 3),
            p95=round(durations[math.ceil(0.95 * len(durations)) - 1], 3),
            maximum=round(durations[-1], 3),
        )
    report.update(
        observation=trial.report["observation"],
        timer_alignment=stats["timer_alignment"],
        first_normal_interval_s=stats["first_normal_interval_s"],
        cerbo_release=stats["cerbo_release"],
        hypotheses=trial.report["hypotheses"],
        statistics=stats,
        timeline=dict(
            power=[[b, w] for _, b, w, _ in result["samples"]],
            limits=[[b, w] for _, b, w in result["limits"]],
            commands=[
                [round(e["utc"] - e["ack_s"] - origin, 4), e["written"], e["value"]]
                for e in writes
            ],
        ),
    )


def analyze(root: Path) -> Row:
    issues: list[str] = []
    events = log_rows(root, issues)
    summary = read_object(root / "summary.json", issues)
    nested = "attempts" in summary or any(root.glob("attempt-*"))
    report = dict(
        issues=issues,
        attempts=[],
        state=(
            summary.get("state")
            if summary.get("state")
            in (
                "completed",
                "no qualifying generation",
                "attempts exhausted without cap",
                "aborted",
            )
            else "unknown"
        ),
        observation="inconclusive",
        timer_alignment="inconclusive",
        registers_restored=None,
        first_normal_interval_s=None,
        cerbo_release=None,
        limit_block_ms=None,
        settings_block_ms=None,
        cap_intents=len(list(root.glob("attempt-*/T.40126")))
        + int((root / "T.40126").exists()),
        cap_writes=sum(
            r.get("written") == 40126 and r.get("value") != 30000 for r in events
        ),
    )
    try:
        if nested:
            trial = validate_day(root, events, summary, report)
        else:
            require(
                "measured" not in summary
                and not any("entering" in r for r in events)
                and "attempt" not in read_object(root / "T.plan", []),
                "Expected the parent directory with all attempts",
            )
            trial = read_trial(root)
            require("T" in trial.report["legs"], "Expected a timer trial")
            report["registers_restored"] = trial.report["legs"]["T"][
                "registers_restored"
            ]
            issues.extend(trial.report["issues"])
        if trial and not issues:
            measurement(trial, report, nested)
    except EvidenceError as e:
        issues.append(str(e))
    except (
        KeyError,
        TypeError,
        IndexError,
        OSError,
        ValueError,
        OverflowError,
        AttributeError,
    ):
        issues.append("Incomplete day evidence")
    return report


def chart(report: Row) -> str:
    """Measured watts and command events on the same dispatch-relative time axis."""
    text = escape(
        json.dumps({k: v for k, v in report.items() if k != "timeline"}, indent=2)
    )
    page: str = (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<title>42019 trial</title>"
        "<style>body{font:16px system-ui;max-width:1040px;margin:auto;padding:20px}"
        "pre{white-space:pre-wrap}svg{width:100%}text{font-size:13px}</style>"
        "<h1>Huawei 42019 · " + report["timer_alignment"] + "</h1>"
    )
    if "timeline" not in report:
        return page + "<pre>" + text + "</pre></html>"
    timeline = report["timeline"]
    commands = timeline["commands"]
    lo: float = min(t for t, _, _ in commands) - 3
    hi: float = max(t for t, _, _ in commands) + 3
    top = max([30000] + [w for _, w in timeline["power"]])

    def x(t: float) -> float:
        return 68 + 880 * (t - lo) / (hi - lo)

    def y(w: float) -> float:
        return 270 - 240 * w / top

    timer = report["statistics"]["timer_s"]
    page += (
        "<p>Blue · measured PV &nbsp; Orange · 40126 readback "
        f"&nbsp; Dashed · {timer} s</p>"
    )
    page += (
        '<svg viewBox="0 0 1030 515" role="img" '
        'aria-label="Power and commands in seconds from dispatch">'
    )
    for w in range(0, top + 1, 5000):
        page += f'<path d="M68 {y(w)}h880" stroke="#dae4ed"/>'
        page += f'<text x="0" y="{y(w)}">{w} W</text>'
    for t in range(0, int(hi), 15):
        page += f'<text x="{x(t)}" y="290">{t}s</text>'
    timer_x = x(report["statistics"]["timer_s"])
    page += f'<path d="M{timer_x} 25v245" stroke="gray" stroke-dasharray="4 4"/>'
    for key, color in (("limits", "#ba540c"), ("power", "#0069ab")):
        if key == "limits":
            for t, w in timeline[key]:
                page += (
                    f'<circle cx="{x(t)}" cy="{y(w)}" r="2.6" fill="{color}">'
                    f"<title>{t:g}s · {w} W</title></circle>"
                )
            continue
        points = " ".join(f"{x(t)},{y(w)}" for t, w in timeline[key])
        page += (
            f'<polyline fill="none" stroke="{color}" '
            f'stroke-width="2" points="{points}"/>'
        )
    for i, (t, a, v) in enumerate(commands):
        row = 318 + 30 * i
        page += f'<path d="M{x(t)} 270V{row}" stroke="#486378" opacity=".38"/>'
        label = x(t) + 5 if t < hi / 2 else x(t) - 190
        page += f'<text x="{label}" y="{row}">{t:g}s · {a} → {v}</text>'
    return page + "</svg><pre>" + text + "</pre></html>"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--html", action="store_true")
    args = parser.parse_args()
    if not args.directory.is_dir():
        parser.error("Expected a local copy")
    report = analyze(args.directory)
    print(chart(report) if args.html else json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
