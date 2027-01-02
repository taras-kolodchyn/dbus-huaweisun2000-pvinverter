"""A saved intention is never authorization to raise a limit."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from ess_watchdog import Recovery  # noqa: E402


def make(tmp_path, stage="confirmed"):
    from simulate_ess_restart import Journal

    path = tmp_path / "pending"
    with Journal(
        path, Recovery.checkpoint("lab", 30000, 9000, 30, 90), "first", 1000
    ) as j:
        if stage != "intent":
            j.acknowledge()
        if stage == "confirmed":
            j.confirm(31, 9000)
    return path


def inspect(path, **changes):
    from simulate_ess_restart import inspect_restart

    args = dict(
        device="lab",
        boot="next",
        uptime=3,
        utc=1010,
        clock_synced=True,
        samples=((2, 9000), (3, 9000)),
        source="grid",
    )
    out = inspect_restart(path, **{**args, **changes})
    assert out["command_w"] is None and out["control_authorized"] is False
    return out["state"]


@pytest.mark.parametrize(
    "stage,expected",
    [
        ("intent", "dispatch-unknown"),
        ("ack", "unconfirmed"),
        ("confirmed", "requalify"),
    ],
)
def test_disk_checkpoint_survives_process_boundary(tmp_path, stage, expected):
    path = make(tmp_path, stage)
    assert path.stat().st_mode & 0o777 == 0o600
    assert inspect(path) == expected
    assert inspect(path) == expected
    with pytest.raises(FileExistsError):
        make(tmp_path)
    assert inspect(path) == expected


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"clock_synced": False}, "clock-untrusted"),
        ({"utc": 990}, "clock-untrusted"),
        ({"utc": 1001}, "clock-untrusted"),
        ({"utc": 1090}, "expired"),
        ({"utc": 1060}, "expired"),
        ({"device": "other"}, "device-mismatch"),
        ({"boot": "first"}, "clock-untrusted"),
        (
            {"boot": "first", "uptime": 40, "samples": ((39, 9000), (40, 9000))},
            "requalify",
        ),
        ({"boot": "first", "uptime": 40, "utc": 1050}, "clock-untrusted"),
        ({"source": "island"}, "source-unverified"),
        ({"source": "generator"}, "source-unverified"),
        ({"samples": ((2, 5000), (3, 5000))}, "foreign-limit"),
        ({"samples": ((2, 30000), (3, 30000))}, "ceiling-observed"),
        ({"samples": ((2, 9000), (3, 4000))}, "unstable"),
        ({"samples": ((1, 9000), (3, 9000))}, "unstable"),
        ({"samples": ((1, 9000), (2, 9000))}, "unstable"),
        ({"samples": ((2, False), (3, False))}, "unstable"),
        ({"samples": ()}, "unstable"),
    ],
)
def test_boot_evidence(tmp_path, changes, expected):
    assert inspect(make(tmp_path), **changes) == expected


@pytest.mark.parametrize(
    "damage", ["truncated", "empty", "edited", "duplicate", "link", "missing"]
)
def test_unusable_journal(tmp_path, damage):
    p = make(tmp_path)
    data = p.read_bytes()
    if damage == "missing":
        p.unlink()
    elif damage == "link":
        target = tmp_path / "other"
        p.rename(target)
        p.symlink_to(target)
    else:
        p.write_bytes(
            {
                "truncated": data[:-2],
                "empty": b"",
                "edited": data.replace(b"9000", b"8000"),
                "duplicate": data + data,
            }[damage]
        )
    assert inspect(p) == "invalid-journal"


def test_actual_process_exit_and_fresh_reader(tmp_path):
    script = TOOLS / "simulate_ess_restart.py"
    p = tmp_path / "out"
    out = subprocess.check_output(
        [sys.executable, "-IS", str(script), "--directory", str(p)]
    )
    cases = json.loads(out)
    assert cases["lost-ack"]["state"] == "dispatch-unknown"
    assert cases["confirmed"]["state"] == "requalify"
    assert cases["external"]["state"] == "foreign-limit"
    assert all(row["command_w"] is None for row in cases.values())
    assert inspect(p / "confirmed") == "requalify"


def test_persistence_failure_aborts_before_dispatch(tmp_path, monkeypatch):
    import simulate_ess_restart as restart

    def fail(fd):
        raise OSError("simulated flush failure")

    monkeypatch.setattr(restart.os, "fsync", fail)
    with pytest.raises(OSError):
        with restart.Journal(
            tmp_path / "intent",
            Recovery.checkpoint("lab", 30000, 9000, 30, 90),
            "first",
            1000,
        ):
            pytest.fail("entered dispatch without durable intent")


def test_readback_must_follow_ack_and_match_request(tmp_path):
    from simulate_ess_restart import Journal

    path = tmp_path / "journal"
    with Journal(
        path, Recovery.checkpoint("lab", 30000, 9000, 30, 90), "first", 1000
    ) as j:
        with pytest.raises(ValueError):
            j.confirm(31, 9000)
        j.acknowledge()
        for tick, watts in [(30, 9000), (34, 9000), (31, 8000)]:
            with pytest.raises(ValueError):
                j.confirm(tick, watts)
    assert inspect(path) == "unconfirmed"


def test_pre_crash_read_cannot_qualify_as_new_evidence(tmp_path):
    assert (
        inspect(
            make(tmp_path),
            boot="first",
            utc=1002,
            uptime=32,
            samples=((31, 9000), (32, 9000)),
        )
        == "unstable"
    )


def test_writer_crashes_leave_the_simulated_inverter_running(tmp_path):
    out = json.loads(
        subprocess.check_output(
            [sys.executable, "-IS", str(TOOLS / "simulate_ess_restart.py")]
        )
    )
    assert out["before-send"]["observed_w"] == 30000
    assert out["lost-ack"]["observed_w"] == out["confirmed"]["observed_w"] == 9000
    assert out["external"]["observed_w"] == 5000
    assert out["before-send"]["state"] == out["lost-ack"]["state"] == "dispatch-unknown"


def test_restart_matrix_never_inherits_command_authority(tmp_path):
    from simulate_ess_restart import simulate

    results = simulate(tmp_path)
    assert {key: row["state"] for key, row in results.items()} == {
        "before-send": "dispatch-unknown",
        "lost-ack": "dispatch-unknown",
        "ack": "unconfirmed",
        "confirmed": "requalify",
        "external": "foreign-limit",
        "bad-clock": "clock-untrusted",
        "generator": "source-unverified",
        "island": "source-unverified",
    }
    for row in results.values():
        assert row["control_authorized"] is False
        assert row["command_w"] is None
