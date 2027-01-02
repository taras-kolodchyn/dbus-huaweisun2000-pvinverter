"""Reject inconsistent attempts even if the final timer trace looks good."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from test_analyze_timer_trial import ACTIVE, ORIGINAL, trial, write

TOOL = Path(__file__).resolve().parents[1] / "tools/analyze_timer_day.py"


def run(path, *flags):
    p = subprocess.run(
        [sys.executable, "-IS", str(TOOL), str(path), *flags],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "test-serial" not in p.stdout and "private detail" not in p.stdout
    return p.stdout if flags else json.loads(p.stdout)


def store_log(folder, rows):
    (folder / "controller.log").write_text("\n".join(map(json.dumps, rows)) + "\n")


def day(root, release=90):
    # Unstable before setup, a weather rollback, then one measured limit.
    all_rows = []
    for i, leg in enumerate(("T", "T2", "T3"), 1):
        d = root / f"attempt-{i}"
        d.mkdir()
        t = (10, 100, 249)[i - 1]
        all_rows.append(
            dict(utc=t - 0.1, stable=leg, values=[[t - 7 + j, 6000] for j in range(7)])
        )
        rows = [
            dict(utc=t, entering=True, attempt=leg),
            dict(utc=t + 0.1, worker="test", leg=leg),
            dict(
                utc=t + 0.3, leg=leg, samples_W=[6000] * 6 + [5500 if i == 1 else 6000]
            ),
        ]
        if i == 1:
            rows.append(dict(utc=11, leg=leg, skipped="unstable irradiance"))
            summary = dict(state="preflight skip", pending=[], restored=[], utc=14)
            code = 12
        elif i == 2:
            write(
                d / "T.plan",
                dict(
                    leg="T",
                    attempt=leg,
                    utc=101,
                    initial=ORIGINAL,
                    baseline=6000,
                    target=5400,
                    speed=500,
                    timer_s=90,
                    serial="test-serial",
                ),
            )
            for addr, value, at in ((42014, 1, 102), (42019, 90, 103)):
                write(d / f"T.{addr}", dict(addr=addr, value=value, utc=at))
                rows.append(dict(utc=at + 0.25, written=addr, value=value, ack_s=0.2))
            rows.append(
                dict(
                    utc=104,
                    leg="T",
                    attempt=leg,
                    prelimit=5600,
                    target=5400,
                    baseline=6000,
                    readback=ACTIVE,
                )
            )
            rows.append(dict(utc=105, rollback_snapshot=ACTIVE))
            cur = ACTIVE.copy()
            for addr, at in ((42019, 106), (42014, 107)):
                rows.append(
                    dict(
                        utc=at,
                        rollback_intent=addr,
                        old=cur[str(addr)],
                        before=cur.copy(),
                    )
                )
                rows.append(dict(utc=at + 0.25, written=addr, value=0, ack_s=0.2))
                cur[str(addr)] = 0
            for delay, utc in [(0, 108), (1, 109), (5, 114)]:
                rows.append(dict(utc=utc, delay_s=delay, checked_originals=ORIGINAL))
            write(d / "T.restored", dict(attempt=leg, utc=115, verified=ORIGINAL))
            rows.append(dict(utc=115, leg="T", attempt=leg, restored=ORIGINAL))
            rows.append(
                dict(
                    utc=116,
                    leg=leg,
                    skipped="changed sunlight",
                    restoration_verified=True,
                )
            )
            receipts = {
                k: hashlib.sha256((d / ("T." + k)).read_bytes()).hexdigest()
                for k in ("plan", "42014", "42019", "restored")
            }
            write(d / "T.retry", dict(attempt=leg, reason="sunlight", sha256=receipts))
            summary = dict(
                state="weather restored", pending=[], restored=["T"], utc=118
            )
            code = 13
        else:
            trial(d, release)
            for f in d.glob("T.*"):
                obj = json.loads(f.read_text())
                if "utc" in obj:
                    obj["utc"] += 150
                if "end" in obj:
                    obj["end"] += 150
                if f.suffix in (".plan", ".restored"):
                    obj["attempt"] = leg
                write(f, obj)
            for line in (d / "controller.log").read_text().splitlines():
                row = json.loads(line)
                row["utc"] += 150
                if "restored" in row or "prelimit" in row:
                    row["attempt"] = leg
                rows.append(row)
            summary = dict(
                json.loads((d / "summary.json").read_text()), utc=411, measured=leg
            )
        rows.append(
            dict(utc=summary["utc"] - 0.5, monitor=True, meter="online", updates=2)
        )
        store_log(d, rows)
        write(d / "summary.json", summary)
        all_rows.extend(rows)
        if i < 3:
            all_rows.append(
                dict(utc=summary["utc"], attempt=leg, code=code, skip=summary["state"])
            )
            write(
                d / "closed.json",
                dict(attempt=leg, utc=summary["utc"] + 0.1, code=code),
            )
    final = dict(summary, utc=412, attempts=["T", "T2", "T3"], restored=["T2", "T3"])
    write(root / "summary.json", final)
    all_rows.append(dict(utc=413, final=final))
    store_log(root, all_rows)
    return root


@pytest.mark.parametrize(
    "release,alignment",
    [(90, "consistent"), (None, "retained"), (74, "early"), (96, "late")],
)
def test_day_corroborates_only_one_command_and_separates_rollback(
    tmp_path, release, alignment
):
    root = day(tmp_path, release)
    r = run(root)
    assert r["issues"] == []
    assert r["cap_writes"] == 1 and r["cap_intents"] == 1
    assert r["registers_restored"] and r["timer_alignment"] == alignment
    assert [a["reason"] for a in r["attempts"]] == [
        "unstable-irradiance",
        "sunlight",
        "measured",
    ]
    assert r["cerbo_release"] == (release is None)
    assert r["limit_block_ms"]["p95"] == 200
    assert r["settings_block_ms"] is None
    assert r["first_normal_interval_s"] == (
        [release - 2, release + 0.2] if release else None
    )
    assert len(r["timeline"]["power"]) == 120
    assert r["timeline"]["commands"][2] == [0, 40126, 5400]
    page = run(root, "--html")
    assert "<svg" in page and "40126" in page and "42019" in page


@pytest.mark.parametrize(
    "damage",
    [
        "extra",
        "digest",
        "pending",
        "mismatch",
        "order",
        "cooldown",
        "missing",
        "intent",
        "early-check",
        "wrong-result",
        "extra-attempt",
        "unverified",
        "gap",
    ],
)
def test_bad_chain_never_inherits_a_successful_last_leg(tmp_path, damage):
    d = day(tmp_path)
    a, b, c = (d / f"attempt-{i}" for i in (1, 2, 3))
    rows = list(map(json.loads, (d / "controller.log").read_text().splitlines()))
    final = rows[-1]["final"]
    if damage == "extra":
        rows.insert(0, dict(utc=3, written=40126, value=400))
    if damage == "digest":
        (b / "T.plan").write_text((b / "T.plan").read_text() + " ")
    if damage == "pending":
        final["pending"] = ["T2"]
    if damage == "mismatch":
        rows[2]["worker"] = "recover"
    if damage == "order":
        final["attempts"] = ["T", "T3", "T2"]
    if damage == "cooldown":
        write(b / "closed.json", dict(attempt="T2", utc=200, code=13))
    if damage == "missing":
        (b / "T.restored").unlink()
    if damage == "intent":
        write(a / "T.40126", {})
    if damage == "early-check":
        rows[1]["utc"] = 900
    if damage == "wrong-result":
        final["result"]["cap_outcome"] = "retained through observation"
    if damage == "extra-attempt":
        (d / "attempt-4").mkdir()
    if damage == "unverified":
        (b / "T.retry").unlink()
    if damage == "gap":
        (a / "closed.json").unlink()
    store_log(d, rows)
    write(d / "summary.json", final)
    r = run(d)
    assert r["issues"] and r["timer_alignment"] == "inconclusive"
    assert r["cerbo_release"] is None and r["first_normal_interval_s"] is None
    if damage == "extra":
        assert r["cap_writes"] == 2


def test_no_generation_is_not_a_positive_timer_result(tmp_path):
    final = dict(
        attempts=[], state="no qualifying generation", utc=3, pending=[], restored=[]
    )
    write(tmp_path / "summary.json", final)
    store_log(tmp_path, [dict(utc=4, final=final)])
    r = run(tmp_path)
    assert not r["issues"] and r["timer_alignment"] == "inconclusive"
    assert r["registers_restored"] is None and r["cap_writes"] == 0


@pytest.mark.parametrize(
    "extra", [dict(written=42014, value=1), dict(rollback_intent=42019)]
)
def test_unowned_parent_operations_block_the_verdict(tmp_path, extra):
    d = day(tmp_path)
    rows = list(map(json.loads, (d / "controller.log").read_text().splitlines()))
    rows.insert(0, dict(utc=1, **extra))
    store_log(d, rows)
    result = run(d)
    assert result["issues"] and result["timer_alignment"] == "inconclusive"


@pytest.mark.parametrize(
    "damage",
    ["threshold", "fresh", "unstable", "restart", "attempt", "receipt", "timer"],
)
def test_metadata_must_agree_with_the_underlying_readings(tmp_path, damage):
    d = day(tmp_path)
    a = d / "attempt-3"
    rows = list(map(json.loads, (d / "controller.log").read_text().splitlines()))
    sub = list(map(json.loads, (a / "controller.log").read_text().splitlines()))
    first = rows.index(sub[0])
    if damage == "threshold":
        rows[first - 1]["values"][2][1] = 999
    if damage == "fresh":
        rows[first - 1]["values"][3] = rows[first - 1]["values"][2]
    if damage == "unstable":
        sub[2]["samples_W"][-1] = 4600
    if damage == "restart":
        sub[-1]["updates"] = 0
    if damage == "attempt":
        next(e for e in sub if "restored" in e)["attempt"] = "T"
    if damage == "receipt":
        next(e for e in sub if "written" in e)["ack_s"] = -1
    if damage == "timer":
        sub[2]["samples_W"] = [4000] * 7
    store_log(a, sub)
    rows[first : first + len(sub)] = sub
    store_log(d, rows)
    result = run(d)
    assert result["issues"] and result["timer_alignment"] == "inconclusive"


def test_a_legacy_aborted_trial_can_prove_recovery_only(tmp_path):
    trial(tmp_path)
    (tmp_path / "T.result").unlink()
    write(tmp_path / "summary.json", dict(state="aborted", restored=["T"], pending=[]))
    r = run(tmp_path)
    assert r["registers_restored"] and r["timer_alignment"] == "inconclusive"
    assert r["limit_block_ms"] is None


def test_copied_measurement_alone_is_not_a_whole_day(tmp_path):
    root = day(tmp_path)
    r = run(root / "attempt-3")
    assert r["issues"] and r["timer_alignment"] == "inconclusive"


def test_communication_skip_never_leaks_the_message_or_implies_a_command(tmp_path):
    d = day(tmp_path)
    root = list(map(json.loads, (d / "controller.log").read_text().splitlines()))
    start = next(i for i, r in enumerate(root) if r.get("entering"))
    end = next(i for i, r in enumerate(root) if r.get("monitor"))
    root[start + 2 : end] = [dict(utc=11, before_plan_error="private detail")]
    store_log(d / "attempt-1", root[start : start + 4])
    store_log(d, root)
    result = run(d)
    assert result["attempts"][0]["reason"] == "communication-before-plan"
    assert result["attempts"][0]["registers_restored"] is None
    assert result["issues"] == [] and result["cap_writes"] == 1
