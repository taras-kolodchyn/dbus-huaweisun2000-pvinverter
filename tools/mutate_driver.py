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
    "modbus_groups.py": ("test_connector_*.py", ("fresh",)),
    "pv_metrics.py": (
        "test_connector_*.py",
        ("pv_summary", "energy_summary", "ac_summary"),
    ),
    "polling.py": ("test_service*.py", ("idle_sample", "mode")),
    "main.py": ("test_service*.py", ("_handlechangedvalue",)),
    "settings_schema.py": ("test_service*.py", ("position",)),
    "process_watchdog.py": ("test_process_budget.py", ("_recent", "remaining")),
    "poll_watchdog.py": (
        "test_poll_watchdog.py",
        ("expired", "begin", "failed", "check", "stalled"),
    ),
    "poll_cycle.py": (
        "test_poll_watchdog.py",
        (
            "probe_rating",
            "watchdog",
            "_check_expiry",
            "_fail",
            "_deliver",
            "_finish_meter",
        ),
    ),
    "block_reader.py": (
        "test_connector_*.py",
        (
            "string_timestamp",
            "_read_live_batch_values",
            "_read_range_group",
            "_after_failed_read",
            "_build_group_read_kwargs",
            "device_status",
        ),
    ),
    "publication.py": ("test_service*.py", ("_write_sample", "publish", "health")),
    "shadow_coordinator.py": ("test_service*.py", ("_estimate", "observe", "refresh")),
    "victron_shadow.py": (
        "test_victron_shadow.py",
        (
            "_blocker",
            "_gx",
            "_meter_clock",
            "_limit",
            "evaluate",
            "_check_context",
            "_match",
        ),
    ),
    "shadow_targets.py": (
        "test_victron_shadow.py",
        (
            "ess_mode",
            "battery_snapshot",
            "grid_snapshot",
            "source_matches",
            "grid_target",
            "source_target",
        ),
    ),
    "victron_reader.py": (
        "test_victron_shadow*.py",
        ("poll", "_request", "_collect", "_left_full"),
    ),
    "gx_batch.py": (
        "test_victron_shadow*.py",
        ("split_requests", "_unpack", "_claim", "_reply", "_error"),
    ),
    "gx_plan.py": ("test_victron_shadow.py", ("request_paths", "stable", "capture")),
    "gx_events.py": (
        "test_gx_*.py",
        (
            "changed",
            "owner_changed",
            "_soc_boundary",
            "ensure",
            "_subscribe",
            "_cleanup",
            "_register",
            "_rule",
            "disconnected",
            "__call__",
            "remove",
            "_release",
            "_lost",
            "close",
        ),
    ),
    "device_identity.py": (
        "test_connector_session.py",
        ("matches", "check_rating", "known"),
    ),
    "history.py": ("test_history_recovery.py", ("read_snapshot", "load")),
    "history_writer.py": ("test_history_writer.py", ("retry_delay", "_complete")),
    "recovery.py": ("test_recovery.py", ("verify", "recent", "delay")),
    "lifecycle.py": ("test_lifecycle.py", ("dispatch",)),
    "meter_energy.py": (
        "test_meter_energy.py",
        ("balance", "decreased", "_late", "_restore", "observe", "summary"),
    ),
    "smart_meter.py": (
        "test_smart_meter.py",
        ("decode_meter", "_decode_field", "poll"),
    ),
    "samples.py": (
        "test_power_shadow.py",
        ("is_power", "measured_generation", "pv_output", "parse", "remaining", "bms_w"),
    ),
    "power_shadow.py": ("test_power_shadow.py", ("_fresh", "_pair", "_estimate")),
    "power_readiness.py": ("test_power_readiness.py", ("read_register", "verdict")),
    "power_limiter.py": ("test_power_limiter.py", ("update", "_validate", "_bounded")),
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


REVERSED: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Lt: ast.GtE,
    ast.Gt: ast.LtE,
}
ARITHMETIC: dict[type[ast.operator], type[ast.operator]] = {
    ast.Mult: ast.Add,
    ast.Div: ast.Mult,
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
}


def _variants(node: ast.expr) -> Iterator[ast.expr]:
    """Produce one expression per changed operator, preserving the input tree."""
    if isinstance(node, ast.Compare):
        for i, op in enumerate(node.ops):
            # Check each bound independently. For a strict variable bound
            # also test inversion of the whole ordering.
            operators = (
                (COMPARISONS, REVERSED)
                if len(node.ops) == 1
                and not isinstance(node.comparators[0], ast.Constant)
                else (COMPARISONS,)
            )
            for changes in operators:
                if change := changes.get(type(op)):
                    altered = copy(node)
                    altered.ops = list(node.ops)
                    altered.ops[i] = change()
                    yield altered
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        yield ast.UnaryOp(op=ast.UAdd(), operand=node.operand)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        yield node.operand
    elif isinstance(node, ast.BoolOp) and len(node.values) == 2:
        connector = ast.Or() if isinstance(node.op, ast.And) else ast.And()
        yield ast.BoolOp(op=connector, values=node.values)
    elif isinstance(node, ast.BinOp) and (operator := ARITHMETIC.get(type(node.op))):
        yield ast.BinOp(left=node.left, op=operator(), right=node.right)


@dataclass(frozen=True)
class Mutant:
    function: str
    line: int
    before: str
    after: str
    source: str


# Omit one standalone side effect, never a call whose result is consumed.
# These actions implement the GX lifecycle even when no comparison is involved.
_OMIT = {
    "ensure": {"self._lost", "self._register"},
    "_subscribe": {"self._cleanup"},
    "_register": {"self._subscribe"},
    "_cleanup": {"receiver.remove"},
    "remove": {"self.match.remove", "bus.remove_signal_receiver"},
    "_release": {"self._pending.update", "self._matches.clear", "self._cleanup"},
    "_lost": {"self._release", "self.revoke"},
    "close": {"self._release"},
}


def _candidates(fn: ast.FunctionDef) -> Iterator[tuple[ast.expr, ast.expr]]:
    actions = _OMIT.get(fn.name)
    for node in ast.walk(fn):
        if isinstance(node, ast.expr):
            for replacement in _variants(node):
                yield node, replacement
        elif (
            actions and isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        ):
            if ast.unparse(node.value.func) in actions:
                yield node.value, ast.Constant(value=None)


def mutations(source: str, functions: tuple[str, ...]) -> Iterator[Mutant]:
    """Replace one operator at a time. AST offsets are UTF-8 byte offsets."""
    lines = source.encode().splitlines(keepends=True)
    tree = ast.parse(source)
    pending = set(functions)
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name not in functions:
            continue
        # Ignore assertion and error-message text, which do not decide behavior.
        excluded = {
            child
            for statement in ast.walk(fn)
            if isinstance(statement, (ast.Assert, ast.Raise))
            for child in ast.walk(statement)
        }
        for node, altered in _candidates(fn):
            if node in excluded:
                continue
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
            *[
                str(p.relative_to(folder))
                for p in sorted((folder / "tests").glob(test))
            ],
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
    if (module, function, before, after) == (
        "victron_shadow.py",
        "_match",
        "stamp > self._matched[0]",
        "stamp >= self._matched[0]",
    ):
        return "The equal-stamp branch above returns on every path before this check."
    return None


def _stage(root: Path, folder: Path, plan: Plan) -> Path:
    """Copy source, test guards and fixture modules into an isolated tree."""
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
    guard = root / "tests" / "conftest.py"
    if guard.exists():
        shutil.copyfile(guard, folder / "tests" / guard.name)
    adapters = root / "tests" / "driver_lab"
    if adapters.is_dir():
        shutil.copytree(
            adapters,
            folder / "tests" / adapters.name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    for pattern in sorted({test for test, _ in plan.values()}):
        files = list((root / "tests").glob(pattern))
        if not files:
            raise ValueError(f"No test modules match {pattern}")
        for path in files:
            shutil.copyfile(path, folder / "tests" / path.name)
    return pkg


def run(root: Path = ROOT, plan: Plan = PLAN) -> dict[str, Any]:
    rows = []
    with TemporaryDirectory(prefix="sun2000-mutants-") as tmp:
        folder = Path(tmp)
        pkg = _stage(root, folder, plan)
        for test in sorted({test for test, _ in plan.values()}):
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
