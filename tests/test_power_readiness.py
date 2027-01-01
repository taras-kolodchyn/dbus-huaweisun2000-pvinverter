from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from dbus_huaweisun2000_pvinverter.power_readiness import (  # noqa: E402
    PowerProbe,
    read_register,
)

RAW = {40125: 1000, 40126: 30000, 42014: 1, 42017: 500, 42019: 30, 45086: 1, 42143: 0}


def scan(values):
    calls = []

    def read(address, quantity, retries, retry_delay):
        calls.append((address, quantity, retries, retry_delay))
        value = values[address]
        if isinstance(value, Exception):
            raise value
        return value.to_bytes(2 * quantity, "big")

    probe = PowerProbe(read, clock=lambda: t)
    for t in range(0, 31, 5):
        row = probe.poll(30000.0)
        assert row["ControlEnabled"] == 0
        if t < 30:
            assert row["State"] == "scanning"
        assert probe.poll(30000) is None
    assert calls == [
        (a, n, 1, 0)
        for a, n in (
            (40125, 1),
            (40126, 2),
            (42014, 1),
            (42017, 2),
            (42019, 2),
            (45086, 1),
            (42143, 1),
        )
    ]
    t = 329
    assert probe.poll(30000) is None
    t = 330
    fresh = probe.poll(30000)
    assert fresh["State"] == "scanning" and fresh["R42017/Value"] is None
    return row


def test_readable_snapshot_never_authorizes_control():
    row = scan(RAW)
    assert row["State"] == "unverified"
    assert "fallback-unverified" in row["Reasons"]
    assert row["R40125/Value"] == 100 and row["R42017/Value"] == 0.5
    assert row["R42143/Value"] == 0 and "42143-mapping-unverified" in row["Reasons"]


@pytest.mark.parametrize(
    "address,raw,reason",
    [
        (40125, 955, "existing-limit"),
        (40126, 0, "existing-limit"),
        (40126, 30001, "invalid"),
        (40125, 1001, "invalid"),
        (42014, 0, "scheduling-disabled"),
        (42014, 2, "invalid"),
        (42017, 99, "invalid"),
        (42019, 0, "no-expiry"),
        (42019, 61, "expiry-over-60s"),
        (42019, 86401, "invalid"),
        (45086, 2, "invalid"),
        (42143, 65535, "invalid"),
        (40126, 0xFFFFFFFF, "invalid"),
        (42019, TimeoutError(), "read-error"),
    ],
)
def test_blockers_are_reported(address, raw, reason):
    row = scan({**RAW, address: raw})
    assert row["State"] == "blocked" and reason in row["Reasons"]


def test_bad_length_and_disconnect_clear_values():
    assert read_register(lambda *a, **k: b"\x01", 40126, 30000) == ("invalid", None)
    probe = PowerProbe(lambda *a, **k: b"\x03\xe8")
    assert probe.poll(30000)["R40125/Value"] == 100
    assert probe.poll(None)["R40125/Value"] is None
    assert probe.poll(30000)["State"] == "scanning"


def test_gradient_floor_and_sixty_second_timer_are_valid():
    row = scan({**RAW, 42017: 100, 42019: 60})
    assert row["State"] == "unverified"
    assert row["R42017/Value"] == 0.1
    assert row["R42019/Value"] == 60
    assert "expiry-over-60s" not in row["Reasons"]


@pytest.mark.parametrize(
    "function,code,expected",
    [(131, 2, "unsupported"), (131, 6, "read-error"), (134, 2, "read-error")],
)
def test_only_fc03_illegal_address_is_unsupported(function, code, expected):
    error = RuntimeError()
    error.function_code = function
    error.exception_code = code
    row = scan({**RAW, 42019: error})
    assert row["R42019/Status"] == expected
    assert row["R42019/Value"] is None
    assert row["State"] == "blocked"
