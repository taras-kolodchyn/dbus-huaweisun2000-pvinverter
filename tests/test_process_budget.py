"""An interrupted launcher cannot clear or extend its own restart allowance."""

import pytest

from dbus_huaweisun2000_pvinverter import process_watchdog as watchdog


@pytest.mark.parametrize(
    "stamps, now, wait",
    [
        ([], 100, 0),
        ([0], 0, 5),
        ([100], 100, 5),
        ([100], 102, 3),
        ([100], 106, 0),
        ([100, 106], 110, 26),
        ([100, 106, 136], 136, 3564),
        ([100, 106, 136], 3699, 1),
        ([100, 106, 136], 3700, 0),
        ([100, 3650, 3699], 3700, 29),
        ([1, 10, 100], 3701, 0),
    ],
)
def test_only_failures_in_the_last_hour_count(tmp_path, stamps, now, wait):
    watchdog._save(tmp_path, stamps)
    assert watchdog.remaining(tmp_path, now) == wait


@pytest.mark.parametrize(
    "bad", [[True], [False], ["5"], [-1], [101], [1, 2, 3, 4], {}, None]
)
def test_invalid_times_must_pause_recovery(tmp_path, bad):
    watchdog._save(tmp_path, bad)
    with pytest.raises(ValueError):
        watchdog.remaining(tmp_path, 100)
