"""Offline simulation of an ESS power limit. No D-Bus or inverter I/O."""

from dataclasses import dataclass
from sys import float_info


@dataclass(frozen=True)
class Decision:
    """A simulated setpoint, with changed relative to the previous decision."""

    limit_watts: int
    reason: str
    changed: bool


def _validate(value: float, name: str, maximum: float = float_info.max) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (float, int))
        or not 0 <= value <= maximum
    ):
        raise ValueError(f"Invalid {name}: {value!r}")
    return value


class PowerLimiter:
    """Model an ESS request in watts, constrained by an independent ceiling.

    All events use caller-supplied monotonic seconds. Call update at the expiry
    deadline even if ESS is silent. The caller chooses the fallback for the
    simulation, which defaults to the configured maximum under the ceiling.
    """

    def __init__(
        self,
        max_watts: int,
        *,
        ceiling_watts: float | None = None,
        fallback_watts: float | None = None,
        step_watts: int = 1,
        hold_seconds: float = 30,
        timeout_seconds: float = 60,
    ) -> None:
        if type(max_watts) is not int or not 0 < max_watts <= float_info.max:
            raise ValueError("max_watts must be a positive integer")
        if type(step_watts) is not int or not 1 <= step_watts <= max_watts:
            raise ValueError("step_watts must be an integer from 1 to max_watts")
        self._max = max_watts
        self._step = step_watts
        self._hold = _validate(hold_seconds, "hold_seconds")
        self._timeout = _validate(timeout_seconds, "timeout_seconds", 60)
        if self._timeout == 0:
            raise ValueError("timeout_seconds must be positive")
        self._ceiling = (
            max_watts
            if ceiling_watts is None
            else _validate(ceiling_watts, "ceiling_watts", max_watts)
        )
        self._fallback = (
            max_watts
            if fallback_watts is None
            else _validate(fallback_watts, "fallback_watts", max_watts)
        )
        self._limit = self._bounded(self._fallback)
        self._now = 0.0
        self._expires_at: float | None = None
        self._request: float = self._limit
        self._pending = self._limit
        self._rise_since: float | None = None

    def _bounded(self, watts: float) -> int:
        return int(min(watts, self._ceiling)) // self._step * self._step

    def update(
        self,
        now: float,
        request_watts: float | None = None,
        *,
        ceiling_watts: float | None = None,
    ) -> Decision:
        """Supply an optional heartbeat and/or replace the persistent ceiling.

        Repeated requests extend the deadline. A clock tick or ceiling change
        alone never does. Invalid events leave the model unchanged.
        """
        _validate(now, "now")
        if now < self._now:
            raise ValueError("Time must be monotonic")
        if request_watts is not None:
            _validate(request_watts, "request_watts", self._max)
        if ceiling_watts is not None:
            self._ceiling = _validate(ceiling_watts, "ceiling_watts", self._max)
        self._now = now
        if self._expires_at is not None and now >= self._expires_at:
            self._expires_at = self._rise_since = None
        if request_watts is not None:
            self._expires_at = now + self._timeout
            self._request = request_watts

        previous = self._limit
        if self._expires_at is None:
            self._limit = self._bounded(self._fallback)
            reason = "fallback"
        elif (target := self._bounded(self._request)) <= previous:
            self._rise_since = None
            self._limit = target
            reason = "tighten" if target < previous else "steady"
        else:
            # Only release headroom that stayed available across the hold.
            if self._rise_since is None:
                self._rise_since, self._pending = now, target
            self._pending = min(self._pending, target)
            if now < self._rise_since + self._hold:
                reason = "hold"
            else:
                self._limit = self._pending
                self._rise_since = now if target > self._limit else None
                self._pending = target
                reason = "raise"
        return Decision(self._limit, reason, previous != self._limit)
