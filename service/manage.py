"""Local daemontools lifecycle and rollback for an unpacked monitoring release."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator

STOP_SECONDS = 15
START_SECONDS = 30
# Discovery can take 120 s, and a configured poll interval can be 100 s.
HEALTH_SECONDS = 360
POLL_SECONDS = 0.5
SERVICE = "com.victronenergy.pvinverter.sun2000"
PACKAGE = Path("src/dbus_huaweisun2000_pvinverter")
SCRIPTS = (
    "install.sh",
    "service/manage.py",
    "service/run",
    "service/log/run",
    "restart.sh",
    "uninstall.sh",
    "configure.sh",
)
HISTORIES = tuple(
    "dbus-huaweisun2000-" + name + ".json" + suffix
    for name in ("meter", "health")
    for suffix in ("", ".bak")
)


def command(*args: str) -> str:
    try:
        return subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=3
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"{args[0]} failed or timed out") from error


def read(path: str) -> str:
    return command("dbus", "-y", SERVICE, path, "GetValue").strip("'\"")


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def copy_file(source: Path, target: Path) -> None:
    if source.is_symlink() or not source.is_file():
        raise RuntimeError(f"Expected a regular file at {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    with target.open("rb") as handle:
        os.fsync(handle.fileno())


def stage_release(source: Path, staged: Path) -> None:
    for name in SCRIPTS:
        copy_file(source / name, staged / name)
        (staged / name).chmod(0o755)
    package = source / PACKAGE
    for required in ("__init__.py", "__main__.py", "main.py"):
        if not (package / required).is_file():
            raise RuntimeError(f"Incomplete release, missing {required}")
    for path in package.rglob("*.py"):
        compile(path.read_bytes(), str(path), "exec")
        copy_file(path, staged / path.relative_to(source))
    copy_file(staged / "service/manage.py", staged.parent / "recover.py")


class Supervisor:
    def __init__(self, path: Path):
        self.path = path

    def status(self) -> int:
        status = command("svstat", str(self.path))
        if "want up" in status or "want down" in status and ": down " not in status:
            return -1
        if ": down " in status:
            return 0
        match = re.search(r": up \(pid (\d+)\)", status)
        if not match:
            raise RuntimeError(f"Cannot verify supervisor state for {self.path}")
        return int(match[1])

    def stop(self) -> None:
        command("svc", "-d", str(self.path))
        deadline = time.monotonic() + STOP_SECONDS
        while self.status():
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out stopping {self.path}")
            time.sleep(POLL_SECONDS)

    def start(self) -> int:
        # svscan discovers new service directories asynchronously at boot.
        deadline = time.monotonic() + START_SECONDS
        while True:
            try:
                command("svc", "-u", str(self.path))
                pid = self.status()
                if pid > 0:
                    return pid
            except RuntimeError:
                pass
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out starting {self.path}")
            time.sleep(POLL_SECONDS)


class Installation:
    def __init__(self, root: Path, service: Path):
        self.root = root
        self.driver = Supervisor(service)
        self.logger = Supervisor(service / "log")
        self.journal = root / ".driver-update"
        self.pending = self.journal / "pending"

    @contextmanager
    def lock(self) -> Iterator[None]:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    def linked(self) -> bool:
        path = self.driver.path
        if path.is_symlink() and path.resolve() == self.root / "service":
            return True
        if path.is_symlink() or path.exists():
            raise RuntimeError(f"Foreign service directory at {path}")
        return False

    def health(self, pid: int, serial: str) -> None:
        deadline = time.monotonic() + HEALTH_SECONDS
        previous = None
        while time.monotonic() < deadline:
            if self.driver.status() != pid:
                raise RuntimeError("Driver stopped or restarted during verification")
            try:
                seen = read("/Serial")
                online = read("/Connected") == "1"
                index = int(read("/UpdateIndex"))
            except (RuntimeError, ValueError):
                previous = None
            else:
                if seen != serial:
                    raise RuntimeError("Unexpected inverter after update")
                if online and previous is not None and previous != index:
                    if self.driver.status() == pid:
                        return
                previous = index if online else None
            time.sleep(POLL_SECONDS)
        raise RuntimeError("No fresh inverter data after update")

    def _files(self) -> Iterator[tuple[Path, Path]]:
        for name in SCRIPTS:
            yield self.root / name, Path(name)
        for name in HISTORIES:
            yield self.root.parent / name, Path("history") / name

    def _prepare(self, stage: Path) -> None:
        for live, name in self._files():
            if live.is_symlink():
                raise RuntimeError(f"Refusing symlink at {live}")
            if live.exists():
                copy_file(live, stage / "backup" / name)
            else:
                marker = stage / "missing" / name
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
        (stage / "pending").touch()
        for folder, _, _ in os.walk(stage, topdown=False):
            sync_directory(Path(folder))
        stage.rename(self.journal)
        sync_directory(self.root)

    def _activate(self) -> None:
        # The boot script can now recover any interruption of the remaining swaps.
        new = self.journal / "candidate"
        for name in SCRIPTS:
            os.replace(new / name, self.root / name)
            sync_directory((self.root / name).parent)
        current = self.root / PACKAGE
        current.rename(self.journal / "original")
        sync_directory(self.journal)
        (new / PACKAGE).rename(current)
        sync_directory(current.parent)

    def _restore(self) -> None:
        original = self.journal / "original"
        current = self.root / PACKAGE
        if original.exists():
            if current.exists():
                current.rename(self.journal / "rejected")
            original.rename(current)
            sync_directory(current.parent)
        # Restore the boot script last. A repeated recovery is idempotent.
        for live, name in reversed(list(self._files())):
            backup = self.journal / "backup" / name
            if backup.exists():
                os.replace(backup, live)
            elif (self.journal / "missing" / name).exists():
                live.unlink(missing_ok=True)
            sync_directory(live.parent)

    def _finish(self) -> None:
        # A crash during cleanup cannot leave a half-deleted rollback journal.
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".done-") as trash:
            self.journal.rename(Path(trash) / "journal")
            sync_directory(self.root)

    def recover(self, serial: str | None = None) -> None:
        if not self.pending.exists():
            return
        linked = self.linked()
        if linked:
            self.driver.stop()
        self._restore()
        self._finish()
        if linked:
            pid = self.driver.start()
            if serial is not None:
                self.health(pid, serial)

    def update(self, source: Path) -> None:
        if not self.linked() or self.journal.exists() or source == self.root:
            raise RuntimeError(
                "Use a separate candidate and recover pending updates first"
            )
        if (self.root / PACKAGE).is_symlink() or not (self.root / PACKAGE).is_dir():
            raise RuntimeError("No existing installed driver package")
        if self.driver.status() <= 0:
            raise RuntimeError("Expected a running service before updating")
        serial = read("/Serial")
        if (
            serial.lower() in ("", "unknown", "0", "none", "x")
            or read("/Connected") != "1"
        ):
            raise RuntimeError("An online inverter with known serial is required")
        with tempfile.TemporaryDirectory(dir=self.root, prefix=".stage-") as directory:
            stage = Path(directory)
            stage_release(source, stage / "candidate")
            self.driver.stop()
            try:
                self._prepare(stage)
                self._activate()
                self.health(self.driver.start(), serial)
            except BaseException:
                if self.pending.exists():
                    self.recover(serial)
                else:
                    self.driver.start()
                raise
            self._finish()


def interrupted(signum: int, frame: object) -> None:
    raise InterruptedError(f"Received signal {signum}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("install", "restart", "remove", "recover", "update")
    )
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    installation = Installation(root, Path("/service") / root.name)
    signal.signal(signal.SIGTERM, interrupted)
    with installation.lock():
        if args.action == "update":
            installation.update(Path(__file__).resolve().parents[1])
        elif args.action == "recover":
            installation.recover()
        else:
            manage(installation, args.action)


def install(installation: Installation, linked: bool) -> None:
    root = installation.root
    service = root / "service"
    for name in SCRIPTS:
        (root / name).chmod(0o755)
    if not linked:
        # Never delete a supervisor's control FIFO or lock, even after unlink.
        for directory in (service, service / "log"):
            state = directory / "supervise"
            if state.is_dir() and not (state / "lock").exists():
                shutil.rmtree(state)
        installation.driver.path.symlink_to(service)
    installation.logger.start()
    installation.driver.start()


def manage(installation: Installation, action: str) -> None:
    if installation.pending.exists():
        raise RuntimeError("Recover the interrupted update first")
    linked = installation.linked()
    if linked:
        installation.driver.stop()
    if action == "install":
        install(installation, linked)
    elif action == "remove":
        if linked:
            installation.logger.stop()
            installation.driver.path.unlink()
            for path in ("service", "service/log"):
                command("svc", "-x", str(installation.root / path))
    elif not linked:
        raise RuntimeError("Driver is not installed")
    else:
        installation.logger.start()
        installation.driver.start()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, SyntaxError) as error:
        sys.exit(f"Driver management failed: {error}")
