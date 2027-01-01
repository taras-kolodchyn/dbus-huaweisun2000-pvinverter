"""Exercise the offline mutation harness with a tiny standalone package."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))


import mutate_driver as lab  # noqa: E402


def test_each_comparison_in_a_chain_changes_independently():
    source = "def valid(x):\n    return 0 <= x < 30\n"
    mutants = list(lab.mutations(source, ("valid",)))
    assert len(mutants) == 2
    outcomes = []
    for mutant in mutants:
        ns = {}
        exec(mutant.source, ns)
        outcomes.append((ns["valid"](0), ns["valid"](30)))
    assert sorted(outcomes) == [(False, False), (True, True)]


def test_missing_targets_cannot_give_an_empty_green_run():
    with pytest.raises(ValueError, match="lost"):
        list(lab.mutations("def check(): return True", ("lost",)))


def test_runner_distinguishes_survivors_from_test_failures_without_editing_source(
    tmp_path,
):
    package = tmp_path / "src" / lab.PACKAGE
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    original = package / "limit.py"
    original.write_text("def valid(x):\n    return 0 <= x < 30\n")
    before = original.read_bytes()
    tests = tmp_path / "tests"
    tests.mkdir()
    case = tests / "test_limit.py"
    case.write_text(
        f"from {lab.PACKAGE}.limit import valid\n" "def test_zero(): assert valid(0)\n"
    )
    plan = {"limit.py": ("test_limit.py", ("valid",))}
    report = lab.run(tmp_path, plan)
    assert report["killed"] == 1
    assert report["survived"] == report["unreviewed"] == 1
    assert original.read_bytes() == before
    case.write_text("def test_broken(): assert False\n")
    with pytest.raises(RuntimeError, match="baseline"):
        lab.run(tmp_path, plan)
    assert original.read_bytes() == before


def test_equivalence_is_scoped_to_the_reviewed_operation():
    args = ("pv_metrics.py", "pv_summary", "current > 0", "current >= 0")
    assert lab.equivalence(*args)
    assert not lab.equivalence("different.py", *args[1:])
    assert not lab.equivalence(args[0], "ac_summary", *args[2:])
    assert not lab.equivalence(*args[:-1], "current < 0")


def test_collection_error_is_not_a_kill(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_data.py").write_text("raise RuntimeError('fixture import failed')")
    with pytest.raises(RuntimeError, match="invalid pytest"):
        lab._test(tmp_path, "test_data.py", "invalid")
