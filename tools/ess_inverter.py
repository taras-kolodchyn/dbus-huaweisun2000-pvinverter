"""Offline inverter dynamics, including delayed readback and command expiry."""

from __future__ import annotations

RAMP_MODES = ("restart", "continue")


class SimulatedInverter:
    """Hidden plant shared by the CSV scenarios and the private D-Bus service."""

    visible_at: float
    ramp_start: float
    expires: float | None
    power: float
    available: float

    def __init__(
        self,
        rating: int,
        ceiling: int,
        available: float,
        gradient: float,
        *,
        device_ttl: int = 10,
        retained_limit: bool = False,
        readback_delay: int = 1,
        response_delay: float = 0,
        recovery_gradient: float | None = None,
        ramp_mode: str = "restart",
    ) -> None:
        if not 0 <= available <= rating or not 0 < gradient <= 100:
            raise ValueError("Invalid available power or gradient")
        if recovery_gradient is not None and not 0 < recovery_gradient <= 100:
            raise ValueError("Invalid recovery gradient")
        if ramp_mode not in RAMP_MODES:
            raise ValueError("Invalid response to a superseding cut")
        self.ramp_mode = ramp_mode
        self.available = available
        self.ramp = rating * gradient / 100
        self.recovery_ramp = (
            None if recovery_gradient is None else rating * recovery_gradient / 100
        )
        self.power = min(available, ceiling)
        self.limit = self.visible = self.ceiling = ceiling
        self.visible_at = self.ramp_start = 0
        self.expires = None
        self.device_ttl = device_ttl
        self.retained_limit = retained_limit
        self.readback_delay = readback_delay
        self.response_delay = response_delay

    def observe(self, second: float) -> int:
        # Time passes even when the controller cannot see the device.
        if second == self.expires and not self.retained_limit:
            self.limit = self.visible = self.ceiling
            self.ramp_start = second
        if second >= self.visible_at:
            self.visible = self.limit
        return self.visible

    def dispatch(self, second: float, command: int | None) -> None:
        """Update register state separately from the simulated AC response."""
        if command is not None:
            if self.limit != command:
                # A tighter cap may preserve an already requested descent,
                # including the part of its start delay still outstanding.
                continuing = (
                    self.ramp_mode == "continue" and command < self.limit < self.power
                )
                self.limit = command
                self.visible_at = second + self.readback_delay
                # Calibrated dispatch delay only describes a reduction.
                rising = self.recovery_ramp is not None and command > self.power
                if not continuing:
                    self.ramp_start = second if rising else second + self.response_delay
            self.expires = second + self.device_ttl if self.device_ttl else None

    def advance(self, second: float, command: int | None) -> None:
        self.dispatch(second, command)
        target = min(self.available, self.limit)
        rate = self.ramp
        if self.recovery_ramp is not None and target > self.power:
            rate = self.recovery_ramp
        step = rate * max(0, min(1, second + 1 - self.ramp_start))
        self.power += max(-step, min(step, target - self.power))
