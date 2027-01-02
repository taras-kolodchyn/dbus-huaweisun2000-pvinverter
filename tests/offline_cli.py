"""Run offline command entry points with isolated arguments and output streams."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"


def run_tool(name, *args, expected=0):
    script = TOOLS / name
    argv = [str(script), *map(str, args)]
    out, err = StringIO(newline=None), StringIO(newline=None)
    code = 0
    # The standalone tools prepend their import paths at startup.
    with (
        patch.object(sys, "argv", argv),
        patch.object(sys, "path", sys.path.copy()),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        try:
            runpy.run_path(str(script), run_name="__main__")
        except SystemExit as exc:
            code = exc.code
    assert code == expected, err.getvalue()
    if expected:
        assert "error:" in err.getvalue()
    return out.getvalue()


def compare_isolated(name, *args):
    """A clean interpreter without site packages must give the same report."""
    result = subprocess.run(
        [sys.executable, "-IS", str(TOOLS / name), *args],
        capture_output=True,
        text=True,
    )
    assert result.returncode in (0, 2), result.stderr
    assert run_tool(name, *args, expected=result.returncode) == result.stdout
    return result
