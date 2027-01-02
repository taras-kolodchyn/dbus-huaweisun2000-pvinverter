"""Validate the modeled electrical source and its feedback before dispatch."""

from __future__ import annotations

from dataclasses import dataclass

from ess_feedback import Feedback, VEBus, placement_room
from ess_telemetry import AGREEMENT_W, Balance, Evidence, valid

RATING = 30000


@dataclass(frozen=True)
class Supply:
    """A single GX snapshot for the AC-Out lab with grid on input 2."""

    tick: int
    source: int
    active: int
    bms: bool
    island_w: int | None = None
    grid_w: int | None = None
    evidence: Evidence | None = None
    feedback: Feedback | None = None
    balance: Balance | None = None

    def feedback_issue(self, now: int) -> str | None:
        """On AC-Out the grid meter and VE.Bus see the same three inputs."""
        f = self.feedback
        if not isinstance(f, Feedback) or f.position != 1 or f.second != now:
            return None
        if self.evidence is None:
            return "missing-evidence"
        ve = f.ve
        if not isinstance(ve, VEBus) or ve.second != now or ve.active_input != 1:
            return None
        if (
            not isinstance(ve.active_in, tuple)
            or len(ve.active_in) != 3
            or any(not valid(w) for w in ve.active_in)
            or any(
                abs(a - b) > AGREEMENT_W
                for a, b in zip(ve.active_in, self.evidence.phases)
            )
        ):
            return "phase-disagreement"
        if (
            ve.charge_limit != self.evidence.charge_w
            or not valid(ve.mppt)
            or self.evidence.mppt_used > ve.mppt
            or self.evidence.mppt_reserve > ve.mppt
            or (
                f.phase_control is True
                and placement_room(f, 0, RATING, mppt_used=self.evidence.mppt_used)
                is None
            )
        ):
            return "dc-disagreement"
        return None

    def mode(self, now: int) -> str:
        if (
            any(type(v) is not int for v in (self.tick, self.source, self.active))
            or self.tick != now
            or self.bms is not True
        ):
            return "unknown"
        mode = {(1, 1): "grid", (240, 240): "island", (2, 0): "generator"}.get(
            (self.source, self.active), "unknown"
        )
        if mode == "grid" and (
            type(self.grid_w) is not int or not 0 <= self.grid_w <= RATING
        ):
            return "unknown"
        return mode
