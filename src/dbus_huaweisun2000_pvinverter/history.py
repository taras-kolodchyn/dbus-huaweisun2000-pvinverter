"""Bounded local history files. Only the storage worker replaces files on GX."""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING
import zlib

from .telemetry import Row

if TYPE_CHECKING:
    from .history_writer import HistoryWriter

LOG = logging.getLogger(__name__)
MAX_BYTES = 256 * 1024


def _json(snapshot: Row) -> bytes:
    return json.dumps(
        snapshot, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def encode(snapshot: Row) -> bytes:
    """Freeze the payload before the next sample can change mutable day totals."""
    data = _json(snapshot)
    checksum = f"{zlib.crc32(data):08x}"
    return _json(dict(snapshot, crc32=checksum))


def read_snapshot(path: Path, *, require_checksum: bool = False) -> Row:
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized history")
    data = json.loads(raw)
    if (
        not isinstance(data, dict)
        or type(data["version"]) is not int
        or data["version"] != 1
    ):
        raise ValueError("invalid history version")
    # Legacy v1 files have no checksum. Both formats still need domain validation.
    if (require_checksum or "crc32" in data) and data.pop(
        "crc32", None
    ) != f"{zlib.crc32(_json(data)):08x}":
        raise ValueError("history checksum mismatch")
    return data


def backup(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def replace_file(path: Path, raw: bytes) -> None:
    temp = NamedTemporaryFile(
        dir=path.parent, prefix="." + path.name + ".", delete=False
    )
    try:
        with temp:
            temp.write(raw)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def write_snapshot(path: Path, raw: bytes) -> None:
    """Each name always resolves to a whole file, including during mirror repair."""
    replace_file(path, raw)
    replace_file(backup(path), raw)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class HistoryFile:
    """Owner-specific validation must complete before installing restored data."""

    def __init__(self, path: Path | None, label: str, writer: HistoryWriter | None):
        self.path = path
        self.label = label
        self.writer = writer
        self.dirty = False

    def load(self, restore: Callable[[Row], bool]) -> None:
        if self.path is None:
            return
        for path in (self.path, backup(self.path)):
            try:
                data = read_snapshot(path)
                if not restore(data):
                    # A valid history for another device supersedes any older mirror.
                    return
            except FileNotFoundError:
                continue
            except (
                OSError,
                KeyError,
                TypeError,
                ValueError,
                OverflowError,
                RecursionError,
            ) as error:
                LOG.warning("Ignoring unreadable %s: %s", self.label, error)
                continue
            if path != self.path:
                LOG.warning("Recovered %s from backup", self.label)
                if self.writer is not None:
                    self.writer.recovered()
                self.save(data)
            return

    def save(self, snapshot: Row) -> None:
        if self.path is None:
            return
        raw = encode(snapshot)
        if self.writer is not None:
            self.writer.submit(self.path, raw)
            return
        # Standalone models have no GLib lifecycle. Retry on the next observation.
        try:
            write_snapshot(self.path, raw)
        except OSError as error:
            LOG.warning("%s is only in memory: %s", self.label, error)
            self.dirty = True
        else:
            self.dirty = False
