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


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("x + y", {3}),
        ("x - y", {7}),
        ("x / y", {10}),
        ("x and y", {5}),
        ("x or y", {2}),
        ("not x", {5}),
        ("x < y", {False, True}),
    ],
)
def test_faults_in_signs_units_logic_and_order(expression, expected):
    source = f"def compute(x, y): return {expression}"
    outcomes = []
    for mutant in lab.mutations(source, ("compute",)):
        ns = {}
        exec(mutant.source, ns)
        outcomes.append(ns["compute"](5, 2))
    assert set(outcomes) == expected


def test_campaign_covers_all_critical_paths_and_has_distinct_mutations():
    package = lab.ROOT / "src" / lab.PACKAGE
    selected = set()
    assert {
        "block_reader.py",
        "poll_cycle.py",
        "poll_watchdog.py",
        "publication.py",
        "shadow_coordinator.py",
        "victron_shadow.py",
        "meter_energy.py",
        "history.py",
        "history_writer.py",
        "lifecycle.py",
    } <= lab.PLAN.keys()
    for name, (_, functions) in lab.PLAN.items():
        variants = lab.mutations((package / name).read_text(), functions)
        for item in variants:
            key = (name, item.source)
            assert key not in selected
            selected.add(key)
    assert len(selected) >= 300


def test_watchdog_campaign_uses_the_same_guards_and_fixtures_as_the_suite(tmp_path):
    staged = lab._stage(lab.ROOT, tmp_path, lab.PLAN)
    assert staged == tmp_path / "src" / lab.PACKAGE
    for name in (
        "tests/conftest.py",
        "tests/driver_lab/monitoring.py",
        "tests/driver_lab/venus.py",
        "tools/simulate_power_limit.py",
        "configure.sh",
    ):
        assert (tmp_path / name).read_bytes() == (lab.ROOT / name).read_bytes()


def test_missing_test_pattern_aborts_instead_of_running_unrelated_tests(tmp_path):
    with pytest.raises(ValueError, match="No test modules match"):
        lab._stage(
            lab.ROOT, tmp_path, {"poll_cycle.py": ("test_missing_*.py", ("update",))}
        )


def test_gx_campaign_can_omit_cleanup_and_revocation_independently():
    code = """
class Events:
    def _lost(self):
        self._release()
        self.revoke()
"""
    operations = []
    for mutant in lab.mutations(code, ("_lost",)):
        ns = {}
        exec(mutant.source, ns)
        events = ns["Events"]()
        calls = []
        events._release = lambda: calls.append("release")
        events.revoke = lambda: calls.append("revoke")
        events._lost()
        operations.append(calls)
    assert sorted(operations) == [["release"], ["revoke"]]
