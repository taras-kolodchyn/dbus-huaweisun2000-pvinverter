import csv
import io
from pathlib import Path
import subprocess
import sys

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "simulate_power_limit.py"


def simulate(*args):
    # Run without site packages, in particular PyModbus and D-Bus.
    return subprocess.run(
        [sys.executable, "-I", "-S", str(TOOL), *args],
        capture_output=True,
        text=True,
    )


def test_demo():
    result = simulate("--step-watts", "300")
    assert result.returncode == 0, result.stderr
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert [(r["second"], r["limit_watts"]) for r in rows if r["changed"] == "1"] == [
        ("0", "5400"),
        ("5", "3000"),
        ("40", "6300"),
        ("45", "5100"),
        ("90", "6300"),
        ("110", "9000"),
    ]
    assert rows[-1]["reason"] == "fallback"


def test_csv_replay_includes_silence_without_resetting_timer_on_ceiling(tmp_path):
    path = tmp_path / "trace.csv"
    path.write_text(
        "second,request_watts,ceiling_watts\n" "0,5000,\n5,5000,\n10,,7000\n120,0,\n"
    )
    result = simulate(path, "--timeout-seconds", "10")
    assert result.returncode == 0, result.stderr
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    assert [r["second"] for r in rows] == ["0", "5", "10", "15", "120", "130"]
    assert rows[3]["reason"] == "fallback"
    assert rows[3]["limit_watts"] == rows[-1]["limit_watts"] == "7000"
    assert rows[4]["limit_watts"] == "0"


@pytest.mark.parametrize("events", ["0,NaN,", "1,200,\n0,300,", "0,100,\n0,200,", ""])
def test_rejects_invalid_trace(tmp_path, events):
    path = tmp_path / "trace.csv"
    path.write_text(f"second,request_watts,ceiling_watts\n{events}")
    result = simulate(path)
    assert result.returncode == 2
    assert "error:" in result.stderr
