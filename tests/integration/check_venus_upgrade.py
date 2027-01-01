"""Collect offline upgrade evidence on private buses in the pinned Venus lab."""

import json

from check_venus_controller import check
from check_venus_ess import check_meter_language, private_bus


def main():
    if not __debug__:
        raise RuntimeError("Run with assertions enabled")
    with private_bus() as address:
        check_meter_language(address)
    cases = [
        check(mode, position, monitor=monitor)
        for mode, position, monitor in (
            (1, 2, True),
            (1, 2, False),
            (1, 1, False),
            (2, 1, False),
        )
    ]
    print(json.dumps(dict(version=1, indicator_lab=True, cases=cases), allow_nan=False))


if __name__ == "__main__":
    main()
