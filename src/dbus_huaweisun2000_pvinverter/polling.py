"""Adaptive read cadence and diagnostics for one inverter."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from . import config


def idle_sample(sample: Mapping[str, object]) -> bool:
    """No usable reading is never evidence of idle generation."""
    watts = []
    for path in ("/Ac/Power", "/Dc/Power", "/Yield/Power"):
        value = sample.get(path)
        if value is None or isinstance(value, bool):
            continue
        if not isinstance(value, (int, float, str, bytes)):
            continue
        try:
            watts.append(abs(float(value)))
        except (ValueError, TypeError, OverflowError):
            continue
    return bool(watts) and all(
        w < config.ADAPTIVE_POLLING_IDLE_POWER_THRESHOLD_W for w in watts
    )


@dataclass(frozen=True)
class PollState:
    """A proposed cycle becomes current only after the PV batch is published."""

    interval_ms: int
    successes: int = 0
    failures: int = 0
    consecutive: int = 0
    idle_count: int = 0
    last_success: float | None = None
    latencies: tuple[float, ...] = ()
    invalid_samples: int = 0

    @property
    def mode(self) -> str:
        if self.consecutive:
            return "offline"
        if self.idle_count >= config.ADAPTIVE_POLLING_IDLE_CONFIRM_CYCLES:
            return "idle"
        return "active"

    @property
    def delay_ms(self) -> int:
        base = self.interval_ms
        if self.consecutive:
            first = max(base, config.ADAPTIVE_POLLING_OFFLINE_MIN_UPDATE_TIME_MS)
            limit = max(first, config.ADAPTIVE_POLLING_OFFLINE_MAX_UPDATE_TIME_MS)
            # Bound the shift even if the device stays offline for months.
            return min(limit, first << min(self.consecutive - 1, limit.bit_length()))
        if self.mode == "idle":
            idle = max(
                base * config.ADAPTIVE_POLLING_IDLE_INTERVAL_MULTIPLIER,
                config.ADAPTIVE_POLLING_IDLE_MIN_UPDATE_TIME_MS,
            )
            return max(base, min(idle, config.ADAPTIVE_POLLING_IDLE_MAX_UPDATE_TIME_MS))
        return base

    def success(
        self, sample: Mapping[str, object], now: float, latency: float
    ) -> PollState:
        return replace(
            self,
            successes=self.successes + 1,
            consecutive=0,
            idle_count=self.idle_count + 1 if idle_sample(sample) else 0,
            last_success=now,
            latencies=(*self.latencies[-9:], latency),
        )

    def invalid_sample(self) -> PollState:
        """A reply proves connectivity only. Preserve the last valid timestamps."""
        return replace(
            self, invalid_samples=self.invalid_samples + 1, consecutive=0, idle_count=0
        )

    def failure(self, *, counted: bool = False) -> PollState:
        # A successful PV publication can reset the backoff before a later
        # stage of an already reported cycle times out.
        if counted:
            return replace(self, consecutive=max(1, self.consecutive), idle_count=0)
        return replace(
            self,
            failures=self.failures + 1,
            consecutive=self.consecutive + 1,
            idle_count=0,
        )

    def diagnostics(self) -> dict[str, str | float | None]:
        return {
            # A failed D-Bus flush may have already changed the cached index.
            "/UpdateIndex": self.successes % 256,
            "/Diagnostics/PollingMode": self.mode,
            "/Diagnostics/SuccessCount": self.successes,
            "/Diagnostics/FailureCount": self.failures,
            "/Diagnostics/InvalidSampleCount": self.invalid_samples,
            "/Diagnostics/ConsecutiveFailures": self.consecutive,
            "/Diagnostics/LastUpdateTimestamp": self.last_success,
            "/Diagnostics/LatencyAverage": (
                round(sum(self.latencies) / len(self.latencies), 1)
                if self.latencies
                else None
            ),
        }
