"""Immutable configuration for the offline ESS laboratory."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any, TypedDict, Unpack

from ess_feedback import ADAPTIVE_MODES, HOLDS
from ess_supply import RATING
from ess_watchdog import validate_timer


@dataclass(frozen=True, slots=True, kw_only=True)
class PlantConfig:
    ceiling: int = RATING
    available: float = 12000
    gradient: float = 0.5
    retained_limit: bool = False
    readback_delay: int = 1
    device_ttl: int = 10
    response_delay: int = 0

    def __post_init__(self) -> None:
        if type(self.ceiling) is not int or not 0 <= self.ceiling <= RATING:
            raise ValueError("Expected an integer ceiling within the rating")
        if (
            type(self.available) not in (int, float)
            or not 0 <= self.available <= RATING
        ):
            raise ValueError("Invalid available power")
        if type(self.gradient) not in (int, float) or not 0 < self.gradient <= 100:
            raise ValueError("Invalid gradient")
        if type(self.retained_limit) is not bool:
            raise ValueError("Expected a boolean retained_limit")
        if type(self.readback_delay) is not int or not 1 <= self.readback_delay <= 60:
            raise ValueError("Expected a readback delay of 1 to 60 seconds")
        if type(self.response_delay) is not int or not 0 <= self.response_delay <= 10:
            raise ValueError("Expected an AC delay from 0 to 10 seconds")
        validate_timer(self.device_ttl)


@dataclass(frozen=True, slots=True, kw_only=True)
class PlannerConfig:
    confirmation_seconds: int = 3
    release_margin: int | None = None
    min_interval: int = 3
    rise_hold: int | str = 30

    @property
    def margin(self) -> int:
        return (
            self.confirmation_seconds
            if self.release_margin is None
            else self.release_margin
        )

    def __post_init__(self) -> None:
        if (
            type(self.confirmation_seconds) is not int
            or not 1 <= self.confirmation_seconds <= 5
        ):
            raise ValueError("Confirmation window must be 1 to 5 seconds")
        if type(self.margin) is not int or not 0 <= self.margin <= 5:
            raise ValueError("Release margin must be 0 to 5 seconds")
        if type(self.min_interval) is not int or not 1 <= self.min_interval <= 5:
            raise ValueError("Small-change interval must be 1 to 5 seconds")
        if self.rise_hold not in ADAPTIVE_MODES and (
            type(self.rise_hold) is not int or self.rise_hold not in HOLDS
        ):
            raise ValueError("Unsupported rise policy")


class CheckedFeatures(TypedDict, total=False):
    check_balance: bool
    forecast: bool
    adaptive: bool
    continuous_feedback: bool
    responsive: bool
    anticipate: bool
    guard_owner: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class RecoveryPolicy:
    source_policy: bool = False
    dongle_guard: bool = False
    check_inputs: bool = False
    check_balance: bool = False
    forecast: bool = False
    adaptive: bool = False
    continuous_feedback: bool = False
    responsive: bool = False
    anticipate: bool = False
    guard_owner: bool = False

    def __post_init__(self) -> None:
        for field in fields(self):
            if type(getattr(self, field.name)) is not bool:
                raise ValueError(f"Expected a boolean {field.name}")
        for option, prerequisite in (
            ("dongle_guard", "source_policy"),
            ("check_inputs", "dongle_guard"),
            ("check_balance", "check_inputs"),
            ("forecast", "check_inputs"),
            ("adaptive", "check_inputs"),
            ("continuous_feedback", "check_inputs"),
            ("responsive", "adaptive"),
            ("anticipate", "responsive"),
        ):
            if getattr(self, option) and not getattr(self, prerequisite):
                raise ValueError(f"{option} requires {prerequisite}")

    @classmethod
    def checked(cls, **features: Unpack[CheckedFeatures]) -> RecoveryPolicy:
        """Use verified inputs and dongle feedback for source recovery studies."""
        return cls(source_policy=True, dongle_guard=True, check_inputs=True, **features)


class ModelOptions(CheckedFeatures, total=False):
    """Compatibility boundary for existing keyword-based simulations."""

    ceiling: int
    available: float
    gradient: float
    retained_limit: bool
    readback_delay: int
    device_ttl: int
    response_delay: int
    confirmation_seconds: int
    release_margin: int | None
    min_interval: int
    rise_hold: int | str
    source_policy: bool
    dongle_guard: bool
    check_inputs: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelConfig:
    plant: PlantConfig = PlantConfig()
    planner: PlannerConfig = PlannerConfig()
    policy: RecoveryPolicy = RecoveryPolicy()

    def __post_init__(self) -> None:
        if self.policy.source_policy:
            if self.plant.ceiling != RATING:
                raise ValueError("Source lab requires the rated ceiling")
            if self.planner != PlannerConfig():
                raise ValueError("Source mode uses its own fixed planner settings")

    @classmethod
    def from_options(cls, options: ModelOptions) -> ModelConfig:
        remaining: dict[str, Any] = dict(options)

        def take(
            group: type[PlantConfig | PlannerConfig | RecoveryPolicy],
        ) -> dict[str, Any]:
            return {
                f.name: remaining.pop(f.name)
                for f in fields(group)
                if f.name in remaining
            }

        config = cls(
            plant=PlantConfig(**take(PlantConfig)),
            planner=PlannerConfig(**take(PlannerConfig)),
            policy=RecoveryPolicy(**take(RecoveryPolicy)),
        )
        if remaining:
            raise TypeError(f"Unknown model options: {sorted(remaining)}")
        return config
