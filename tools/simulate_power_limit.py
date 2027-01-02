"""Replay one-second ESS limit events entirely offline, without D-Bus or Modbus."""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import Any
    from simulation_types import Event, Tick

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dbus_huaweisun2000_pvinverter.power_limiter import PowerLimiter  # noqa: E402

FIELDS = ("second", "request_watts", "ceiling_watts")
DEMO = (
    (0, 5401, None),
    (5, 3000, None),
    (10, 6500, None),
    (30, 6500, None),
    (45, None, 5100),
    (50, 6500, None),
    (60, None, 9000),
)


def events(source: Iterable[str]) -> Iterator[Event]:
    rows = csv.reader(source)
    if tuple(next(rows, ())) != FIELDS:
        raise ValueError(f"Expected CSV header {','.join(FIELDS)}")
    for second, request, ceiling in rows:
        yield int(second), float(request) if request else None, (
            float(ceiling) if ceiling else None
        )


def simulate(
    trace: Iterable[Event], *, max_watts: int, timeout_seconds: int, **options: Any
) -> Iterator[Tick]:
    limiter = PowerLimiter(max_watts, timeout_seconds=timeout_seconds, **options)
    previous = -1
    ceiling: float = max_watts
    deadline = -1

    def advance(until: int) -> Iterator[Tick]:
        # The model cannot change again in silence after the fallback.
        for tick in range(previous + 1, min(until, deadline) + 1):
            decision = limiter.update(tick)
            if decision.changed or tick == deadline:
                yield tick, None, ceiling, decision

    for second, request, new_ceiling in trace:
        if second <= previous:
            raise ValueError("Seconds must be non-negative and strictly increasing")
        yield from advance(second - 1)
        if request is not None:
            deadline = second + timeout_seconds
        if new_ceiling is not None:
            ceiling = new_ceiling
        yield second, request, ceiling, limiter.update(
            second, request, ceiling_watts=new_ceiling
        )
        previous = second

    if previous < 0:
        raise ValueError("Trace contains no events")
    yield from advance(deadline)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "trace", type=Path, nargs="?", help="CSV file (default: 30 kW demo)"
    )
    parser.add_argument("--max-watts", type=int, default=30000)
    parser.add_argument("--step-watts", type=int, default=1)
    parser.add_argument("--fallback-watts", type=int)
    parser.add_argument("--hold-seconds", type=int, default=30)
    parser.add_argument("--timeout-seconds", type=int, default=60)
    args = vars(parser.parse_args())
    path = args.pop("trace")
    writer = csv.writer(sys.stdout, lineterminator="\n")

    def replay(trace: Iterable[Event]) -> None:
        writer.writerow((*FIELDS, "limit_watts", "reason", "changed"))
        for second, request, ceiling, result in simulate(trace, **args):
            writer.writerow(
                (
                    second,
                    request,
                    ceiling,
                    result.limit_watts,
                    result.reason,
                    int(result.changed),
                )
            )

    try:
        if path is None:
            replay(DEMO)
        else:
            with path.open(encoding="utf-8-sig", newline="") as source:
                replay(events(source))
    except (OSError, csv.Error, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
