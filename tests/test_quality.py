"""Exercise the PR thresholds with independent, deliberately marginal counts."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

CHECK = Path(__file__).resolve().parents[1] / "ci" / "quality.py"


def file_counts(lines, branches, total=10000):
    return {
        "summary": {
            "covered_lines": lines,
            "num_statements": total,
            "covered_branches": branches,
            "num_branches": total,
        }
    }


def report():
    return {
        "meta": {"branch_coverage": True},
        "files": {
            "src/driver.py": file_counts(9900, 9800),
            "tools/replay.py": file_counts(9500, 9500),
            "tests/test.py": file_counts(10000, 10000),
        },
    }


def check(tmp_path, data, before=None):
    cmd = [sys.executable, str(CHECK), "current.json"]
    for folder, name in [("src", "driver"), ("tools", "replay")]:
        (tmp_path / folder).mkdir(exist_ok=True)
        (tmp_path / folder / f"{name}.py").touch()
    (tmp_path / "current.json").write_text(json.dumps(data))
    if before:
        (tmp_path / "prior.json").write_text(json.dumps(before))
        cmd.extend(["--previous", "prior.json"])
    return subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True)


def test_exact_threshold_passes_and_previous_results_never_change_verdict(tmp_path):
    old = report()
    old["files"]["src/driver.py"] = file_counts(10000, 9700)
    run = check(tmp_path, report(), old)
    assert run.returncode == 0, run.stderr
    assert "-1.00" in run.stdout and "+1.00" in run.stdout
    assert "9500/10000" in run.stdout


@pytest.mark.parametrize(
    "path,counts",
    [
        ("src/driver.py", file_counts(9899, 10000)),
        ("src/driver.py", file_counts(10000, 9799)),
        ("tools/replay.py", file_counts(200000, 189999, 200000)),
        ("tools/replay.py", file_counts(9499, 9500)),
        ("tools/replay.py", file_counts(10001, 10000)),
        ("src/driver.py", file_counts(0, 0, 0)),
    ],
)
def test_other_metrics_or_rounding_cannot_hide_a_failure(tmp_path, path, counts):
    data = report()
    data["files"][path] = counts
    run = check(tmp_path, data)
    assert run.returncode != 0
    assert "FAIL" in run.stdout


def test_missing_source_or_missing_branch_data_is_not_a_pass(tmp_path):
    data = report()
    data["meta"]["branch_coverage"] = False
    assert check(tmp_path, data).returncode != 0
    (tmp_path / "tools" / "untested.py").touch()
    run = check(tmp_path, report())
    assert run.returncode != 0
    assert "untested.py" in run.stdout
