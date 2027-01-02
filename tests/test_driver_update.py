"""Run the installer transaction in a temporary tree with simulated daemontools."""

import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
DRIVER = "dbus_huaweisun2000_pvinverter"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    candidate = tmp_path / "new"
    live = tmp_path / "live"
    for root, label in ((candidate, "new"), (live, "old")):
        for name in (
            "install.sh",
            "uninstall.sh",
            "restart.sh",
            "configure.sh",
            "service/run",
            "service/log/run",
        ):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, root / name)
        package = root / "src" / DRIVER
        package.mkdir(parents=True)
        (package / "__main__.py").write_text(f"version='{label}'")
        (package / "__init__.py").touch()
        (package / "main.py").touch()
    shutil.copy2(ROOT / "service/manage.py", candidate / "service/manage.py")
    (live / "local.conf").write_text("keep settings")
    for suffix in ("meter.json", "health.json", "meter.json.bak"):
        (tmp_path / ("dbus-huaweisun2000-" + suffix)).write_text("saved")
    service = tmp_path / "supervised"
    service.symlink_to(live / "service")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("svc", "svstat", "dbus"):
        program = bin_dir / name
        program.write_text("""#!/bin/sh
cd "$LAB" || exit 1
case "${0##*/}" in
svc)
    echo "$*" >> calls
    case "$1" in
      -d) echo down > state ;;
      -u) echo up > state ;;
      -x) exit 0 ;;
      *) exit 2 ;;
    esac ;;
svstat)
    if [ -f starting ]; then echo "$1: down 1 seconds, want up"
    elif [ -f unexpected ]; then echo 'unknown status'
    elif [ -f stuck ]; then echo "$1: up (pid 42) 30 seconds"
    elif [ -f state ] && [ "$(cat state)" = down ]; then echo "$1: down 2 seconds"
    else echo "$1: up (pid 52) 3 seconds"
    fi ;;
dbus)
    [ "$4" = GetValue ] || exit 4
    version=$(cat live/src/dbus_huaweisun2000_pvinverter/__main__.py)
    case "$3" in
      /Serial)
          if [ -f wrong ] && [ "$version" = "version='new'" ]; then echo B02
          else echo "'A01'"; fi ;;
      /Connected) echo 1 ;;
      /UpdateIndex)
          if [ -f frozen ] && [ "$version" = "version='new'" ]; then
              echo changed > dbus-huaweisun2000-meter.json
              echo changed > dbus-huaweisun2000-health.json.bak
              echo 1
          else
              echo tick >> ticks
              wc -l < ticks
          fi ;;
      *) exit 5 ;;
    esac ;;
esac
""")
        program.chmod(0o755)
    monkeypatch.setenv("LAB", str(tmp_path))
    monkeypatch.setenv("PATH", str(bin_dir) + ":/usr/bin:/bin")
    return live, candidate, service


def management(monkeypatch):
    file = ROOT / "service/manage.py"
    assert file.exists(), "Missing guarded update entry point"
    spec = importlib.util.spec_from_file_location("driver_admin", file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "START_SECONDS", 0.3)
    monkeypatch.setattr(m, "STOP_SECONDS", 0.25)
    monkeypatch.setattr(m, "HEALTH_SECONDS", 0.4)
    monkeypatch.setattr(m, "POLL_SECONDS", 0.01)
    return m


def admin(lab, monkeypatch):
    return management(monkeypatch).Installation(lab[0], lab[2])


def version(root):
    return (root / "src" / DRIVER / "__main__.py").read_text()


def preserved(live):
    assert (live / "local.conf").read_text() == "keep settings"
    assert not (live / ".driver-update/pending").exists()
    for suffix in ("meter.json", "health.json", "meter.json.bak"):
        assert (live.parent / ("dbus-huaweisun2000-" + suffix)).read_text() == "saved"
    assert not (live.parent / "dbus-huaweisun2000-health.json.bak").exists()


def test_update_waits_for_fresh_measurements_before_commit(lab, monkeypatch):
    live, candidate, service = lab
    admin(lab, monkeypatch).update(candidate)
    assert version(live) == "version='new'"
    assert service.resolve() == live / "service"
    assert (live.parent / "ticks").read_text().count("tick") >= 2
    preserved(live)


@pytest.mark.parametrize(
    "failure", ["wrong", "frozen", "stuck", "unexpected", "starting"]
)
def test_failure_preserves_previous_installation(lab, monkeypatch, failure):
    live, candidate, _ = lab
    (live.parent / failure).touch()
    with pytest.raises(RuntimeError):
        admin(lab, monkeypatch).update(candidate)
    assert version(live) == "version='old'"
    if failure in ("wrong", "frozen"):
        assert (live.parent / "state").read_text().strip() == "up"
        assert not (live / "service/manage.py").exists()
        assert (live.parent / "ticks").read_text().count("tick") >= 2
    if failure in ("unexpected", "starting"):
        assert not (live.parent / "calls").exists()
    preserved(live)


def test_partial_package_does_not_stop_running_service(lab, monkeypatch):
    live, candidate, _ = lab
    (candidate / "src" / DRIVER / "main.py").write_text("if !")
    with pytest.raises((RuntimeError, SyntaxError)):
        admin(lab, monkeypatch).update(candidate)
    assert not (live.parent / "calls").exists()
    assert version(live) == "version='old'"


@pytest.mark.parametrize(
    "stop_after",
    [
        "install.sh",
        "service/manage.py",
        "service/run",
        "service/log/run",
        "restart.sh",
        "uninstall.sh",
        "configure.sh",
        ".driver-update/original",
        f"src/{DRIVER}",
        "health",
    ],
)
def test_interrupted_activation_recovers_from_disk_on_next_boot(
    lab, monkeypatch, stop_after
):
    live, candidate, supervised = lab
    previous = {
        path.relative_to(live): path.read_bytes()
        for path in live.rglob("*")
        if path.is_file()
    }
    for path in candidate.rglob("*"):
        if path.is_file() and path.suffix == ".sh":
            path.write_text(path.read_text() + "\n# candidate\n")

    # Exit after the actual rename, bypassing finally, signal handlers and rollback.
    code = """from manage import Installation
from pathlib import Path
import os, sys
target = Installation(Path(sys.argv[1]), Path(sys.argv[2]))

def interrupted(move):
    def swap(source, destination):
        move(source, destination)
        if Path(destination) == target.root / sys.argv[3]:
            os._exit(39)
    return swap

os.replace = interrupted(os.replace)
os.rename = interrupted(os.rename)
target.health = lambda *args: os._exit(39 if sys.argv[3] == "health" else 40)
target.update(Path.cwd().parent)
"""
    child = subprocess.run(
        [sys.executable, "-B", "-c", code, str(live), str(supervised), stop_after],
        cwd=candidate / "service",
        timeout=8,
    )
    assert child.returncode == 39
    assert (live / ".driver-update/pending").exists()
    if stop_after == ".driver-update/original":
        assert not (live / "src" / DRIVER).exists()
    if stop_after == "health":
        assert version(live) == "version='new'"
    admin(lab, monkeypatch).recover()
    assert {
        path.relative_to(live): path.read_bytes()
        for path in live.rglob("*")
        if path.is_file()
    } == previous
    preserved(live)


def test_stuck_candidate_blocks_rollback_until_safe_to_replace(lab, monkeypatch):
    live, candidate, service = lab
    target = admin(lab, monkeypatch)

    def fail(*args):
        (live.parent / "stuck").touch()
        raise RuntimeError("candidate failed")

    monkeypatch.setattr(target, "health", fail)
    with pytest.raises(RuntimeError, match="Timed out stopping"):
        target.update(candidate)
    assert version(live) == "version='new'"
    assert target.pending.exists()
    service.unlink()
    (live.parent / "stuck").unlink()
    target.recover()
    target.recover()
    assert version(live) == "version='old'"
    preserved(live)


def test_foreign_service_and_simultaneous_updates_are_rejected(lab, monkeypatch):
    live, candidate, service = lab
    target = admin(lab, monkeypatch)
    with target.lock():
        with pytest.raises(BlockingIOError):
            with target.lock():
                pytest.fail("acquired two exclusive locks")
    service.unlink()
    service.symlink_to(candidate / "service")
    with pytest.raises(RuntimeError, match="Foreign service"):
        target.update(candidate)
    assert not (live.parent / "calls").exists()
    preserved(live)


def test_cli_serializes_boot_update_and_removal_in_live_directory(lab, monkeypatch):
    live, candidate, service = lab
    m = management(monkeypatch)
    target = m.Installation(live, service)

    def installation(root, path):
        assert root == live and path == Path("/service/live")
        return target

    def invoke(action):
        monkeypatch.setattr(sys, "argv", ["manage.py", action, str(live)])
        m.main()

    monkeypatch.setattr(m, "Installation", installation)
    monkeypatch.setattr(m, "__file__", str(candidate / "service/manage.py"))
    monkeypatch.setattr(m.signal, "signal", lambda *_: None)
    invoke("update")
    assert version(live) == "version='new'"
    invoke("recover")
    invoke("restart")
    invoke("remove")
    invoke("remove")
    assert not service.is_symlink()
    with pytest.raises(RuntimeError, match="not installed"):
        invoke("restart")
    stale = live / "service/supervise"
    locked = live / "service/log/supervise"
    stale.mkdir()
    locked.mkdir()
    (locked / "lock").touch()
    invoke("install")
    invoke("install")
    assert not stale.exists() and (locked / "lock").exists()
    assert service.resolve() == live / "service"
    target.journal.mkdir()
    target.pending.touch()
    with pytest.raises(RuntimeError, match="Recover"):
        invoke("remove")
    assert service.is_symlink()


def test_update_preflight_keeps_service_running(lab, monkeypatch):
    live, candidate, _ = lab
    m = management(monkeypatch)
    target = m.Installation(live, lab[2])
    with pytest.raises(RuntimeError, match="separate candidate"):
        target.update(live)
    (candidate / "src" / DRIVER / "main.py").unlink()
    with pytest.raises(RuntimeError, match="Incomplete"):
        target.update(candidate)
    (candidate / "configure.sh").unlink()
    with pytest.raises(RuntimeError, match="regular file"):
        target.update(candidate)
    monkeypatch.setattr(m, "read", lambda _: "unknown")
    with pytest.raises(RuntimeError, match="online inverter"):
        target.update(candidate)
    (live / "src" / DRIVER).rename(live / "moved")
    with pytest.raises(RuntimeError, match="No existing"):
        target.update(candidate)
    assert not (live.parent / "calls").exists()


def test_unexpected_history_link_cancels_preparation_and_resumes_original(
    lab, monkeypatch
):
    live, candidate, _ = lab
    extra = live.parent / "dbus-huaweisun2000-health.json.bak"
    extra.symlink_to(live / "local.conf")
    with pytest.raises(RuntimeError, match="symlink"):
        admin(lab, monkeypatch).update(candidate)
    assert (live.parent / "state").read_text().strip() == "up"
    assert version(live) == "version='old'"
    assert extra.is_symlink() and extra.read_text() == "keep settings"


def test_supervisor_unavailable_times_out_and_restarted_pid_cannot_pass(
    lab, monkeypatch
):
    live, _, service = lab
    m = management(monkeypatch)
    target = m.Installation(live, service)
    (live.parent / "bin/svc").unlink()
    with pytest.raises(RuntimeError, match="Timed out starting"):
        target.driver.start()
    with pytest.raises(RuntimeError, match="restarted"):
        target.health(999, "A01")


def test_read_failure_breaks_health_streak_and_rollover_is_valid(lab, monkeypatch):
    m = management(monkeypatch)
    target = m.Installation(lab[0], lab[2])
    indices = iter(["23", "unavailable", "255", "0", "extra"])

    def read(path):
        if path == "/UpdateIndex":
            return next(indices)
        return "1" if path == "/Connected" else "A01"

    monkeypatch.setattr(m, "read", read)
    target.health(52, "A01")
    assert next(indices) == "extra"


def test_termination_during_activation_rolls_back(lab, monkeypatch):
    live, candidate, service = lab
    m = management(monkeypatch)
    target = m.Installation(live, service)
    activate = target._activate

    def interrupted():
        activate()
        m.interrupted(m.signal.SIGTERM, None)

    monkeypatch.setattr(target, "_activate", interrupted)
    with pytest.raises(InterruptedError, match="Received signal"):
        target.update(candidate)
    assert version(live) == "version='old'"
    preserved(live)
