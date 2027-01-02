"""A saved intention is never authorization to raise a limit."""

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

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


@pytest.mark.parametrize(
    "boot,utc", [("", 1000), ("  ", 1000), ("first", 0), ("first", True)]
)
def test_invalid_intent_is_rejected_before_creating_journal(tmp_path, boot, utc):
    from simulate_ess_restart import Journal

    path = tmp_path / "intent"
    with pytest.raises(ValueError, match="Invalid ESS intent"):
        Journal(path, Recovery.checkpoint("lab", 30000, 9000, 30, 90), boot, utc)
    assert not path.exists()


@pytest.fixture
def writer(monkeypatch):
    import simulate_ess_restart as restart

    # Intercept only this module's exit. Real process death is tested separately.
    def stop(code):
        raise SystemExit(code)

    local_os = SimpleNamespace(**vars(restart.os))
    local_os._exit = stop
    monkeypatch.setattr(restart, "os", local_os)
    return restart


@pytest.mark.parametrize(
    "boundary,sent,stage",
    [
        ("before-send", False, "intent"),
        ("lost-ack", True, "intent"),
        ("ack", True, "ack"),
        ("confirmed", True, "confirmed"),
    ],
)
def test_writer_persists_only_evidence_received_before_interruption(
    tmp_path, writer, boundary, sent, stage
):
    path = tmp_path / "journal"
    pipe = Mock()

    def check_intent(watts):
        intent, last = writer.read(path)
        assert intent["entry"]["limit"] == watts == 9000
        assert last["stage"] == "intent"

    def replies():
        yield "ack"
        assert writer.read(path)[1]["stage"] == "ack"
        yield 9000

    pipe.send.side_effect = check_intent
    pipe.recv.side_effect = replies()
    with pytest.raises(SystemExit) as exit_info:
        writer.crash_writer(path, boundary, pipe)
    assert exit_info.value.code == 42
    assert pipe.send.call_count == int(sent)
    assert writer.read(path)[1]["stage"] == stage


@pytest.mark.parametrize(
    "replies,error,state",
    [
        (["refused"], RuntimeError, "dispatch-unknown"),
        (["ack", 8500], ValueError, "unconfirmed"),
    ],
)
def test_invalid_writer_reply_does_not_promote_journal(
    tmp_path, writer, replies, error, state
):
    pipe = Mock()
    pipe.recv.side_effect = replies
    path = tmp_path / "journal"
    with pytest.raises(error):
        writer.crash_writer(path, "confirmed", pipe)
    assert inspect(path) == state
    pipe.send.assert_called_once_with(9000)


@pytest.mark.parametrize("timeout", [True, False])
def test_failed_child_never_supplies_observations_and_closes_pipe(
    tmp_path, monkeypatch, timeout
):
    import simulate_ess_restart as restart

    ctx = Mock()
    parent, child = Mock(), Mock()
    ctx.Pipe.return_value = (parent, child)
    parent.poll.return_value = not timeout
    parent.recv.return_value = 9000
    writer = ctx.Process.return_value
    writer.is_alive.return_value = timeout
    writer.exitcode = None if timeout else 1
    monkeypatch.setattr(restart.multiprocessing, "get_context", lambda method: ctx)
    message = "No synthetic dispatch" if timeout else "did not reach the crash point"
    with pytest.raises(RuntimeError, match=message):
        restart.interrupted(tmp_path / "journal", "confirmed")
    child.close.assert_called_once()
    parent.close.assert_called_once()
    writer.join.assert_called_once()
    if timeout:
        parent.recv.assert_not_called()
        writer.terminate.assert_called_once()
    else:
        writer.terminate.assert_not_called()


@pytest.mark.parametrize("duplicate_or_older", [33, 34])
def test_replayed_sample_cannot_qualify_a_release(duplicate_or_older):
    watch = Recovery(Recovery.checkpoint("lab", 30000, 9000, 30), "lab", 30000)
    assert watch.tick(34, 9000).state == "checking"
    bad = watch.tick(duplicate_or_older, 9000)
    assert bad.state == "conflict" and bad.command_watts is None
    assert watch.tick(35, 9000).command_watts is None


def test_completed_recovery_cannot_release_a_later_foreign_limit():
    watch = Recovery(Recovery.checkpoint("lab", 30000, 9000, 30), "lab", 30000)
    watch.tick(34, 30000)
    assert watch.tick(35, 30000).state == "restored"
    assert watch.record is None
    for tick in (36, 37, 38):
        result = watch.tick(tick, 5000)
        assert result.state == "restored" and result.command_watts is None
