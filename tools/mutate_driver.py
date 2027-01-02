"""Run first-order mutations against a temporary, offline copy of the driver."""

import ast
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator, Mapping
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.etree import ElementTree

PACKAGE = "dbus_huaweisun2000_pvinverter"
ROOT = Path(__file__).resolve().parents[1]
# Each entry runs just the relevant unit tests. No integration or device clients.
Plan = Mapping[str, tuple[str, tuple[str, ...]]]
PLAN: Plan = {
    "sun2000_modbus/inverter.py": ("test_inverter.py", ("_checked_payload",)),
    "modbus_groups.py": ("test_connector_modbus.py", ("fresh",)),
    "pv_metrics.py": (
        "test_connector_modbus.py",
        ("pv_summary", "energy_summary", "ac_summary"),
    ),
    "polling.py": ("test_service.py", ("idle_sample", "mode")),
    "main.py": ("test_service.py", ("_handlechangedvalue",)),
    "poll_cycle.py": ("test_service.py", ("probe_rating",)),
    "smart_meter.py": ("test_smart_meter.py", ("decode_meter", "poll")),
    "power_shadow.py": ("test_power_shadow.py", ("_fresh", "meter_only", "pv_problem")),
    "power_readiness.py": ("test_power_readiness.py", ("read_register", "verdict")),
    "power_limiter.py": ("test_power_limiter.py", ("update",)),
}
COMPARISONS: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
}


def _variants(node: ast.expr) -> Iterator[ast.expr]:
    """Produce one expression per changed operator, preserving the input tree."""
    if isinstance(node, ast.Compare):
        for i, op in enumerate(node.ops):
            change = COMPARISONS.get(type(op))
            if change is not None:
                altered = copy(node)
                altered.ops = list(node.ops)
                altered.ops[i] = change()
                yield altered
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        yield ast.UnaryOp(op=ast.UAdd(), operand=node.operand)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        yield ast.BinOp(left=node.left, op=ast.Add(), right=node.right)


@dataclass(frozen=True)
class Mutant:
    function: str
    line: int
    before: str
    after: str
    source: str


def mutations(source: str, functions: tuple[str, ...]) -> Iterator[Mutant]:
    """Replace one operator at a time. AST offsets are UTF-8 byte offsets."""
    lines = source.encode().splitlines(keepends=True)
    tree = ast.parse(source)
    pending = set(functions)
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name not in functions:
            continue
        for node in ast.walk(fn):
            if not isinstance(node, ast.expr):
                continue
            for altered in _variants(node):
                if node.end_lineno is None or node.end_col_offset is None:
                    raise ValueError(f"Missing end position in {fn.name}")
                pending.discard(fn.name)
                before = ast.unparse(node)
                after = ast.unparse(altered)
                left = (
                    b"".join(lines[: node.lineno - 1])
                    + lines[node.lineno - 1][: node.col_offset]
                )
                right = lines[node.end_lineno - 1][node.end_col_offset :] + b"".join(
                    lines[node.end_lineno :]
                )
                changed = left.decode() + "(" + after + ")" + right.decode()
                yield Mutant(fn.name, node.lineno, before, after, changed)
    if pending:
        raise ValueError(f"No mutations for {sorted(pending)}")


def _test(folder: Path, test: str, label: str) -> str | None:
    """Return the failing test. Refuse to score collection or setup errors."""
    report = folder / "result.xml"
    report.unlink(missing_ok=True)
    env = os.environ.copy()
    env.pop("PYTHONOPTIMIZE", None)
    env.update(
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTEST_ADDOPTS="",
        PYTHONPATH=os.pathsep.join(
            filter(None, [str(folder / "src"), env.get("PYTHONPATH")])
        ),
    )
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-xq",
            "--tb=short",
            "--junitxml",
            str(report),
            "tests/" + test,
        ],
        cwd=folder,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=40,
        text=True,
    )
    if result.returncode in (0, 1) and report.exists():
        root = ElementTree.parse(report)
        if not root.findall(".//error") and not root.findall(".//skipped"):
            if result.returncode == 0 and root.findall(".//testcase"):
                return None
            for case in root.findall(".//testcase"):
                if case.find("failure") is not None:
                    return case.get("name")
    raise RuntimeError(
        f"{label}: invalid pytest run for {test}\n{result.stdout[-1200:]}"
    )


def equivalence(module: str, function: str, before: str, after: str) -> str | None:
    """Keep reviewed survivors in the raw score, including their rationale."""
    if (module, function, before, after) == (
        "pv_metrics.py",
        "pv_summary",
        "current > 0",
        "current >= 0",
    ):
        return "Zero current adds zero to both sums for finite string voltages."
    return None


def run(root: Path = ROOT, plan: Plan = PLAN) -> dict[str, Any]:
    rows = []
    with TemporaryDirectory(prefix="sun2000-mutants-") as tmp:
        folder = Path(tmp)
        pkg = folder / "src" / PACKAGE
        shutil.copytree(
            root / "src" / PACKAGE,
            pkg,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        (folder / "tests").mkdir()
        if (root / "tools").exists():
            (folder / "tools").mkdir()
            for tool in (root / "tools").glob("*.py"):
                shutil.copyfile(tool, folder / "tools" / tool.name)
            shutil.copyfile(root / "configure.sh", folder / "configure.sh")
        for test in sorted({test for test, _ in plan.values()}):
            shutil.copyfile(root / "tests" / test, folder / "tests" / test)
            failure = _test(folder, test, "baseline")
            if failure:
                raise RuntimeError(f"Failing baseline: {test}::{failure}")

        for path, (test, functions) in plan.items():
            target = pkg / path
            source = target.read_text()
            for mutant in mutations(source, functions):
                target.write_text(mutant.source)
                failure = _test(folder, test, f"{path}:{mutant.line}")
                reviewed = (
                    None
                    if failure
                    else equivalence(path, mutant.function, mutant.before, mutant.after)
                )
                rows.append(
                    dict(
                        module=path,
                        function=mutant.function,
                        line=mutant.line,
                        reviewed=reviewed,
                        before=mutant.before,
                        after=mutant.after,
                        test=test,
                        killed_by=failure,
                    )
                )
            target.write_text(source)
    if not rows:
        raise ValueError("Empty mutation plan")
    killed = sum(row["killed_by"] is not None for row in rows)
    reviewed_count = sum(row["reviewed"] is not None for row in rows)
    return dict(
        killed=killed,
        survived=len(rows) - killed,
        reviewed=reviewed_count,
        unreviewed=len(rows) - killed - reviewed_count,
        mutations=rows,
    )


if __name__ == "__main__":
    results = run()
    print(json.dumps(results, indent=2))
    sys.exit(int(results["unreviewed"] > 0))
