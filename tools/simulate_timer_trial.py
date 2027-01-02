"""Offline 42019 trial. No inverter, network, GX services or wall-clock waits."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ess_watchdog import (  # noqa: E402
    DEVICE_TIMERS,
    TRIAL_ORIGINAL,
    Recovery,
    Watchdog,
    observation_seconds,
)

SCENARIOS = ("observe", "hang", "reboot", "restart", "conflict")
DEVICE = "synthetic-sun2000"


def save(path: Path, record: str) -> None:
    """Publish a complete simulated intent before carrying out its action."""
    staging = path.with_suffix(".new")
    with staging.open("w", encoding="ascii") as f:
        f.write(record)
        f.flush()
        os.fsync(f.fileno())
    staging.replace(path)


def simulate(
    *, device_ttl: int = 90, scenario: str = "observe", retained_limit: bool = False
) -> Row:
    if scenario not in SCENARIOS:
        raise ValueError("Unknown scenario")
    end = observation_seconds(device_ttl)
    with TemporaryDirectory(prefix="sun2000-sim-") as directory:
        return run(
            Path(directory) / "journal", device_ttl, end, scenario, retained_limit
        )


class _RecoveryRunner:
    """Simulated GX state. The inverter clock keeps running across reboots."""

    def __init__(self, journal: Path, scenario: str, timer: int, end: int) -> None:
        self.journal = journal
        self.scenario = scenario
        self.timer = timer
        self.end = end
        self.watch: Watchdog | None = Watchdog()
        self.worker: Recovery | None = None
        self.start: int | None = None
        self.restarts = 0
        self.actions: list[Row] = []
        self.state = "observing"

    def _start(self, now: int) -> bool:
        if self.watch is None:
            # Start directly in recovery, using only the saved intent.
            self.restarts += 1
        else:
            heartbeat = self.scenario not in ("hang", "restart") or now <= 20
            if not self.watch.tick(now, heartbeat) and now < self.end:
                return False
        if self.start is None:
            self.start = now
        self.worker = Recovery(
            self.journal.read_text(encoding="ascii"),
            DEVICE,
            30000,
            device_ttl=self.timer,
            trial=True,
        )
        return True

    def tick(self, now: int, values: dict[str, int]) -> bool:
        """Return true when recovery is terminal."""
        if self.scenario in ("reboot", "conflict") and 21 <= now < 36:
            # Neither the watchdog nor the planner survives. The clock and
            # simulated inverter keep advancing while the GX is unavailable.
            self.watch = self.worker = None
            if self.scenario == "conflict" and now == 34:
                values["40126"] = 6500
            return False
        if self.worker is None and not self._start(now):
            return False
        assert self.worker is not None
        self.state = self.worker.tick(now, values).state
        if self.state in ("restored", "conflict"):
            return True
        if self.worker.action:
            assert self.worker.record is not None
            save(self.journal, self.worker.record)
            key, value = self.worker.action
            self.actions.append(dict(second=now, address=int(key), value=value))
            values[key] = value
            if self.scenario == "restart" and self.restarts == 0:
                # Throw away volatile state even before confirmed readback.
                self.watch = self.worker = None
        return False


def run(journal: Path, timer: int, end: int, scenario: str, retained: bool) -> Row:
    # One 10% cut from 6 kW. The simulation begins at dispatch, after setup.
    cap = 5400
    save(journal, Recovery.checkpoint(DEVICE, 30000, cap, 0, timer, trial=True))
    values = {**TRIAL_ORIGINAL, "40126": cap, "42014": 1, "42019": timer}
    runner = _RecoveryRunner(journal, scenario, timer, end)
    device_release = verified = None
    for now in range(end + 16):
        if now == timer and not retained and values["40126"] == cap:
            values["40126"] = TRIAL_ORIGINAL["40126"]
            device_release = now

        if runner.tick(now, values):
            if runner.state == "restored":
                verified = now
            break

    return dict(
        scenario=scenario,
        timer_s=timer,
        retained_limit=retained,
        device_release_s=device_release,
        recovery_start_s=runner.start,
        restarts=runner.restarts,
        actions=runner.actions,
        verified_s=verified,
        state=runner.state,
        restored=verified is not None and values == TRIAL_ORIGINAL,
        final=values,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS, default=90)
    parser.add_argument("--scenario", choices=SCENARIOS, default="observe")
    parser.add_argument("--retained-limit", action="store_true")
    print(json.dumps(simulate(**vars(parser.parse_args())), indent=2))


if __name__ == "__main__":
    main()
