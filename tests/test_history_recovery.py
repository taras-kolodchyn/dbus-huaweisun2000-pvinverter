"""History format compatibility and interrupted file replacement."""

from datetime import UTC
import json
from pathlib import Path
import subprocess
import sys

import pytest

from dbus_huaweisun2000_pvinverter import history
from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy, Reading


def snapshot(imported=120):
    return dict(
        version=1, source="one", period=0, days=[[1798761600, imported * 100, 2400]]
    )


def recover(path):
    meter = MeterEnergy(path, source="one", zone=UTC)
    meter.observe(
        {
            "State": "online",
            "LastUpdateTimestamp": 1798790400,
            "Energy/Import": 128,
            "Energy/Export": 26,
        }
    )
    return meter.reading()


@pytest.mark.parametrize(
    "bad",
    [
        b"null",
        b"[]",
        b'{"version":2}',
        b'{"version":true}',
        b" " * (history.MAX_BYTES + 1),
        b'{"version":1}',
        b'{"version":1,"source":"one","period":0,"days":null}',
    ],
)
def test_invalid_file_never_seeds_counters(tmp_path, bad):
    path = tmp_path / "history"
    path.write_bytes(bad)
    assert recover(path) == Reading(0, 0, True)


def test_legacy_opening_is_restored_without_rewriting_it(tmp_path):
    path = tmp_path / "history"
    raw = json.dumps(snapshot()).encode()
    path.write_bytes(raw)
    assert recover(path) == Reading(8, 2)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("before_rename,expected_import", [(1, 8), (2, 7)])
def test_process_interrupted_between_sync_and_rename(
    tmp_path, before_rename, expected_import
):
    path = tmp_path / "meter.json"
    history.write_snapshot(path, history.encode(snapshot()))
    # Kill only the ephemeral child, without running its cleanup handlers.
    code = """
import os,sys
from pathlib import Path
sys.path.insert(0,'src')
from dbus_huaweisun2000_pvinverter import history
path=Path(sys.argv[1])
rename=os.replace
def crash(src,dst):
    if Path(dst)==Path(sys.argv[2]):
        os._exit(42)
    return rename(src,dst)
os.replace=crash
history.write_snapshot(path,sys.argv[3].encode())
"""
    target = path if before_rename == 1 else history.backup(path)
    result = subprocess.run(
        [
            sys.executable,
            "-IB",
            "-c",
            code,
            str(path),
            str(target),
            history.encode(snapshot(121)).decode(),
        ],
        timeout=10,
        capture_output=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    assert result.returncode == 42, result.stderr
    assert recover(path) == Reading(expected_import, 2)
    assert history.backup(path).read_bytes() == history.encode(snapshot())
    assert recover(history.backup(path)) == Reading(8, 2)


def test_invalid_primary_and_backup_start_as_partial_without_crossing_devices(tmp_path):
    path = tmp_path / "history"
    history.write_snapshot(path, history.encode(snapshot()))
    history.backup(path).write_text("{")
    path.write_text("{")
    assert recover(path) == Reading(0, 0, True)
    assert path.read_bytes() == history.backup(path).read_bytes()


def test_foreign_primary_never_falls_through_to_old_matching_backup(tmp_path):
    path = tmp_path / "history"
    history.backup(path).write_bytes(history.encode(snapshot()))
    path.write_bytes(history.encode(dict(snapshot(), source="different")))
    assert recover(path) == Reading(0, 0, True)


def test_size_limit_includes_exact_boundary_and_rejects_trailing_garbage(tmp_path):
    path = tmp_path / "meter.json"
    data = history.encode(snapshot())
    path.write_bytes(data.ljust(history.MAX_BYTES))
    assert recover(path) == Reading(8, 2)
    path.write_bytes(data.ljust(history.MAX_BYTES + 1))
    assert recover(path) == Reading(0, 0, True)


def test_checksum_catches_plausible_corruption_before_validation(tmp_path):
    path = tmp_path / "meter.json"
    raw = history.encode(snapshot())
    data = json.loads(raw)
    data["days"][0][1] += 100
    path.write_text(json.dumps(data))
    assert recover(path) == Reading(0, 0, True)


def test_valid_backup_is_restored_and_queued_in_background(tmp_path):
    from dbus_huaweisun2000_pvinverter.history_writer import HistoryWriter

    path = tmp_path / "meter.json"
    original = history.encode(snapshot())
    history.backup(path).write_bytes(original)
    with HistoryWriter() as writer:
        restored = MeterEnergy(path, zone=UTC, source="one", writer=writer)
        assert restored.period == 0
        assert writer.status().recovered == 1
    assert path.read_bytes() == original


def test_boot_guard_requires_a_checksum_even_though_legacy_history_allows_none(
    tmp_path,
):
    path = tmp_path / "guard"
    path.write_text(json.dumps(snapshot()))
    with pytest.raises(ValueError):
        history.read_snapshot(path, require_checksum=True)
