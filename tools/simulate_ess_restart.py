"""Crash a synthetic ESS writer and inspect its disk journal without device I/O."""

import argparse
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_source_recovery import SourceRecovery  # noqa: E402
from ess_watchdog import ESS_TIMEOUT, Recovery  # noqa: E402
from simulate_venus_ess import SimulatedInverter  # noqa: E402

RATING = 30000
STAGES = ("intent", "ack", "confirmed")


def line(payload, previous=b""):
    # Detect torn, reordered and mixed records. This is not authentication.
    data = json.dumps(payload, sort_keys=True, allow_nan=False).encode()
    digest = hashlib.sha256(previous + data).hexdigest().encode()
    return digest + b" " + data + b"\n"


def validate(intent):
    entry = intent["entry"]
    device = entry["device"]
    model = Recovery(json.dumps(entry), device, RATING, device_ttl=entry["ttl"])
    if not (
        type(intent["version"]) is int
        and intent["version"] == 1
        and isinstance(intent["boot"], str)
        and intent["boot"].strip()
        and isinstance(device, str)
        and device.strip()
        and type(intent["utc"]) is int
        and intent["utc"] > 0
        and not model.blocked
        and not entry["released"]
    ):
        raise ValueError("Invalid ESS intent")
    return entry


class Journal:
    """One append-only transaction per file. Persist intent before dispatch."""

    def __init__(self, path, record, boot, utc):
        self.intent = dict(version=1, boot=boot, utc=utc, entry=json.loads(record))
        self.entry = validate(self.intent)
        self.path = Path(path)
        self.previous = b""
        self.index = 0

    def __enter__(self):
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        self.file = os.fdopen(fd, "wb")
        try:
            self._append("intent", **self.intent)
            parent = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        except BaseException:
            self.file.close()
            raise
        return self

    def __exit__(self, *args):
        self.file.close()

    def _append(self, stage, **fields):
        if self.index >= len(STAGES) or STAGES[self.index] != stage:
            raise ValueError("Unexpected journal transition")
        data = line(dict(stage=stage, **fields), self.previous)
        self.file.write(data)
        self.file.flush()
        os.fsync(self.file.fileno())
        self.previous = data
        self.index += 1

    def acknowledge(self):
        self._append("ack")

    def confirm(self, second, watts):
        verify_readback(self.entry, second, watts)
        self._append("confirmed", second=second, watts=watts)


def verify_readback(entry, second, watts):
    if not (
        type(second) is int
        and 0 < second - entry["sent"] <= SourceRecovery.CONFIRM_S
        and type(watts) is int
        and watts == entry["limit"]
    ):
        raise ValueError("Unconfirmed synthetic limit")


def read(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing journal")
    with path.open("rb") as f:
        data = f.read(8193)
    lines = data.splitlines(keepends=True)
    if len(data) > 8192 or not 1 <= len(lines) <= len(STAGES):
        raise ValueError("Invalid journal size")
    previous = b""
    for expected, raw in zip(STAGES, lines):
        payload = json.loads(raw.partition(b" ")[2])
        if raw != line(payload, previous) or payload["stage"] != expected:
            raise ValueError("Invalid journal record")
        previous = raw
        if expected == "intent":
            intent = payload
            entry = validate(intent)
        elif expected == "confirmed":
            verify_readback(entry, payload["second"], payload["watts"])
    return intent, payload


def inspect_restart(path, *, device, boot, uptime, utc, clock_synced, samples, source):
    """Return evidence only. No journal state can resume the old lease."""

    def result(state):
        return dict(state=state, command_w=None, control_authorized=False)

    try:
        intent, last = read(path)
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OverflowError,
        OSError,
        RecursionError,
    ):
        return result("invalid-journal")
    entry = intent["entry"]
    if device != entry["device"]:
        return result("device-mismatch")
    if not (
        clock_synced is True
        and type(utc) is int
        and type(uptime) is int
        and uptime >= 1
        and isinstance(boot, str)
        and boot.strip()
    ):
        return result("clock-untrusted")
    age = utc - intent["utc"]
    elapsed = last.get("second", entry["sent"]) - entry["sent"]
    if boot == intent["boot"]:
        if age != uptime - entry["sent"] or age < elapsed:
            return result("clock-untrusted")
    elif age < uptime + elapsed:
        return result("clock-untrusted")
    if age >= min(entry["ttl"], ESS_TIMEOUT):
        return result("expired")
    if boot == intent["boot"] and age - 1 <= elapsed:
        return result("unstable")
    if source != "grid":
        return result("source-unverified")
    if not (
        isinstance(samples, (tuple, list))
        and len(samples) == 2
        and all(
            isinstance(row, (tuple, list))
            and len(row) == 2
            and type(row[0]) is int
            and row[0] == uptime - 1 + i
            and type(row[1]) is int
            and 0 <= row[1] <= RATING
            for i, row in enumerate(samples)
        )
        and samples[0][1] == samples[1][1]
    ):
        return result("unstable")
    watts = samples[1][1]
    if watts not in (RATING, entry["limit"]):
        return result("foreign-limit")
    if last["stage"] == "intent":
        return result("dispatch-unknown")
    if watts == RATING:
        return result("ceiling-observed")
    if last["stage"] == "ack":
        return result("unconfirmed")
    return result("requalify")


def crash_writer(path, case, pipe):
    """The parent simulates the inverter. Lose the writer at one exact boundary."""
    planner = SourceRecovery("lab", RATING, 90)
    plan = planner.tick(30, 9000, RATING, source="grid")
    with Journal(path, planner.record, "first", 1000) as journal:
        if case == "before-send":
            os._exit(42)
        pipe.send(plan.command_watts)
        if case == "lost-ack":
            os._exit(42)
        if pipe.recv() != "ack":
            raise RuntimeError("Missing simulated acknowledgement")
        journal.acknowledge()
        if case == "ack":
            os._exit(42)
        journal.confirm(31, pipe.recv())
        os._exit(42)


def interrupted(path, case):
    ctx = multiprocessing.get_context("spawn")
    plant = SimulatedInverter(RATING, RATING, 12000, 0.5, device_ttl=90)
    parent, child = ctx.Pipe()
    writer = ctx.Process(target=crash_writer, args=(path, case, child))
    writer.start()
    child.close()
    try:
        if case != "before-send":
            if not parent.poll(10):
                raise RuntimeError("No synthetic dispatch")
            plant.dispatch(30, parent.recv())
            if case != "lost-ack":
                parent.send("ack")
                if case != "ack":
                    parent.send(plant.observe(31))
        writer.join(10)
        if writer.exitcode != 42:
            raise RuntimeError("Synthetic writer did not reach the crash point")
    finally:
        parent.close()
        if writer.is_alive():
            writer.terminate()
            writer.join()
    if case == "external":
        plant.dispatch(35, 5000)
    return ((2, plant.observe(39)), (3, plant.observe(40)))


def simulate(directory):
    samples = {
        case: interrupted(directory / case, case)
        for case in ("before-send", "lost-ack", "ack", "external", "confirmed")
    }
    result = {}
    for case in (*samples, "bad-clock", "generator", "island"):
        key = case if case in samples else "confirmed"
        verdict = inspect_restart(
            directory / key,
            device="lab",
            boot="next",
            uptime=3,
            utc=1010,
            clock_synced=case != "bad-clock",
            samples=samples[key],
            source=case if case in ("generator", "island") else "grid",
        )
        result[case] = dict(**verdict, observed_w=samples[key][-1][1])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--directory", type=Path, help="New private synthetic journal directory"
    )
    args = parser.parse_args()
    if args.directory:
        args.directory.mkdir(mode=0o700)
        cases = simulate(args.directory)
    else:
        with tempfile.TemporaryDirectory() as directory:
            cases = simulate(Path(directory))
    print(json.dumps(cases, indent=2))
