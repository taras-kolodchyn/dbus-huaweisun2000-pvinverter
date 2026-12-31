"""One synthetic FC16 limit, four timer hypotheses, no control renewals."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulate_smart_dongle import (  # noqa: E402
    TIMER_MODES,
    DEVICE_TIMERS,
    RATING,
    private_dongle,
)

CUT = 7
CASES = (
    "poll",
    "silent-open",
    "cerbo-loss",
    "ethernet-loss",
    "dongle-restart",
    "brief-loss",
)


def measure(mode, case, ttl=90):
    if case not in CASES or type(ttl) is not int or ttl not in DEVICE_TIMERS:
        raise ValueError("Unsupported scenario or timer")
    end = CUT + ttl + 5
    down = {
        "cerbo-loss": end + 1,
        "ethernet-loss": ttl + 2,
        "dongle-restart": ttl + 3,
        "brief-loss": 2,
    }.get(case)
    expired = observed = last_read = None
    first_reconnected = None
    failures = 0
    with private_dongle(timer_mode=mode, device_ttl=ttl) as d:
        d.write(40126, 9000)
        d.advance()
        for t in range(1, end + 1):
            if t == CUT and down:
                event = "dongle-restart" if case == "dongle-restart" else "outage"
                d.inject(event, down)
            actual = d.snapshot()["limit_w"]
            if actual == RATING and expired is None:
                expired = t
            if t < CUT or case not in ("silent-open", "cerbo-loss"):
                try:
                    limit = d.read(40126)
                except ConnectionError:
                    failures += 1
                else:
                    if t >= CUT and down and first_reconnected is None:
                        first_reconnected = t
                    if limit == RATING and observed is None:
                        observed = t
                    last_read = t
            d.advance()
        writes = d.snapshot()["accepted"]
    return dict(
        mode=mode,
        case=case,
        ttl_s=ttl,
        cut_s=CUT if case != "poll" else None,
        end_s=end,
        writes=writes,
        expires_s=expired,
        observed_s=observed,
        last_read_s=last_read,
        reconnect_s=first_reconnected,
        failed_reads=failures,
    )


def compare(timers=DEVICE_TIMERS):
    return [
        measure(mode, case, ttl)
        for ttl in timers
        for mode in TIMER_MODES
        for case in CASES
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device-ttl", type=int, choices=DEVICE_TIMERS)
    ttl = parser.parse_args().device_ttl
    print(json.dumps(compare((ttl,) if ttl else DEVICE_TIMERS), indent=2))
