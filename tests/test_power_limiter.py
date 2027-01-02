import pathlib
import sys

import pytest

SRC_DIR = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC_DIR))

from dbus_huaweisun2000_pvinverter.power_limiter import (  # noqa: E402
    Decision,
    PowerLimiter,
)


def test_tightens_immediately_without_rounding_above_the_request():
    limiter = PowerLimiter(30_000, step_watts=300)
    assert limiter.update(0, 5401) == Decision(5400, "tighten", True)
    assert limiter.update(0.1, 5399.99) == Decision(5100, "tighten", True)
    assert limiter.update(0.2, 5101) == Decision(5100, "steady", False)
    assert limiter.update(0.3, 0) == Decision(0, "tighten", True)


def test_rise_releases_only_the_lowest_sustained_limit():
    limiter = PowerLimiter(30_000, hold_seconds=10)
    limiter.update(0, 5400)
    assert limiter.update(1, 8000) == Decision(5400, "hold", False)
    assert limiter.update(5, 6100).limit_watts == 5400
    assert limiter.update(11, 7800) == Decision(6100, "raise", True)
    assert limiter.update(20.9).limit_watts == 6100
    assert limiter.update(21) == Decision(7800, "raise", True)


def test_external_limit_cancels_pending_rise_and_persists_across_timeout():
    limiter = PowerLimiter(30_000, ceiling_watts=10_000, fallback_watts=8000)
    assert limiter.update(0) == Decision(8000, "fallback", False)
    limiter.update(1, 4000)
    limiter.update(2, 9500)
    assert limiter.update(31, ceiling_watts=3000) == Decision(3000, "tighten", True)
    assert limiter.update(32, ceiling_watts=5000) == Decision(3000, "hold", False)
    assert limiter.update(61.9).limit_watts == 3000
    assert limiter.update(62) == Decision(5000, "fallback", True)
    assert limiter.update(80, ceiling_watts=0) == Decision(0, "fallback", True)
    assert limiter.update(81, ceiling_watts=30_000) == Decision(8000, "fallback", True)


def test_heartbeat_extends_lifetime_without_reissuing_the_same_value():
    limiter = PowerLimiter(30_000)
    limiter.update(0, 5400)
    for now in range(5, 601, 5):
        assert limiter.update(now, 5400) == Decision(5400, "steady", False)
    assert limiter.update(659.9).limit_watts == 5400
    assert limiter.update(660) == Decision(30_000, "fallback", True)


def test_timeout_bypasses_pending_rise_at_fractional_deadline():
    limiter = PowerLimiter(30_000, hold_seconds=90, step_watts=300)
    limiter.update(0, 3000)
    limiter.update(4.1, 6000)
    assert limiter.update(64).limit_watts == 3000
    assert limiter.update(64.1) == Decision(30_000, "fallback", True)


def test_timeout_releases_to_lower_configured_fallback():
    limiter = PowerLimiter(30_000, fallback_watts=1500, hold_seconds=0)
    assert limiter.update(0, 5700) == Decision(5700, "raise", True)
    assert limiter.update(60) == Decision(1500, "fallback", True)


def test_renewed_request_after_a_gap_cannot_reuse_an_expired_hold():
    limiter = PowerLimiter(30_000, timeout_seconds=10, hold_seconds=5)
    limiter.update(0, 0)
    limiter.update(1, 5000)
    assert limiter.update(11, 6000) == Decision(0, "hold", False)
    assert limiter.update(16) == Decision(6000, "raise", True)


@pytest.mark.parametrize(
    "invalid", [True, "100", -1, 30_001, 10**400, float("nan"), float("inf")]
)
def test_invalid_input_does_not_refresh_request_or_update_ceiling(invalid):
    limiter = PowerLimiter(30_000)
    limiter.update(0, 5000)
    with pytest.raises(ValueError):
        limiter.update(59, invalid, ceiling_watts=1)
    with pytest.raises(ValueError):
        limiter.update(59, 4500, ceiling_watts=invalid)
    assert limiter.update(60) == Decision(30_000, "fallback", True)


@pytest.mark.parametrize("invalid", [1, -1, True, float("nan"), float("inf")])
def test_events_use_monotonic_time(invalid):
    limiter = PowerLimiter(30_000)
    limiter.update(2, 5000)
    with pytest.raises(ValueError):
        limiter.update(invalid, 0)
    assert limiter.update(2).limit_watts == 5000


@pytest.mark.parametrize(
    "options",
    [
        {"max_watts": 0},
        {"step_watts": 0},
        {"step_watts": 0.5},
        {"step_watts": 30_001},
        {"ceiling_watts": -1},
        {"fallback_watts": 30_001},
        {"hold_seconds": -1},
        {"timeout_seconds": 0},
        {"timeout_seconds": 61},
    ],
)
def test_invalid_configuration(options):
    with pytest.raises(ValueError):
        PowerLimiter(**{"max_watts": 30_000, **options})


def test_second_increase_must_wait_for_its_own_hold_period():
    limiter = PowerLimiter(30000, hold_seconds=10)
    limiter.update(0, 1000)
    limiter.update(1, 2000)
    assert limiter.update(11, 2000) == Decision(2000, "raise", True)
    assert limiter.update(25, 3000) == Decision(2000, "hold", False)
    assert limiter.update(35, 3000) == Decision(3000, "raise", True)
