"""Read-only evidence for an uncertain limit in the isolated ESS timing lab."""

from dataclasses import dataclass

from ess_response import TOLERANCE
from ess_telemetry import AGREEMENT_W

MAX_SITE_GAP_MS = 1500


@dataclass(frozen=True)
class Intent:
    sent: int
    previous: int
    target: int
    before: int


class Reconciliation:
    """Keep independent site observations across a Modbus interruption.

    Two matching register polls alone cannot distinguish a cloud from a cut.
    Site samples must cover the descent, including the disconnected interval.
    A missing or contradictory trajectory cannot be repaired by a later plateau.
    """

    invalid: str | None
    issue: str | None
    first: int | None
    last_good: tuple[int, int] | None
    ac: float

    def __init__(self, intent: Intent, rating: int, rate_w_s: float) -> None:
        self.intent = intent
        self.rating = rating
        self.rate = rate_w_s
        self.first = self.last_good = None
        self.revalidating = False
        self.stamp, self.ac = intent.sent, intent.before
        self.interior = False
        self.invalid = self.issue = None

    def site(self, stamp: int, ac_w: float, solar_floor_w: float) -> None:
        """Consume a synchronous AC balance and independent solar lower bound."""
        if self.invalid:
            return
        target = self.intent.target
        if type(stamp) is not int or not 0 < stamp - self.stamp <= MAX_SITE_GAP_MS:
            self.invalid = "site-gap"
        elif any(
            type(w) not in (int, float) or not 0 <= w <= self.rating
            for w in (ac_w, solar_floor_w)
        ):
            self.invalid = "invalid-site"
        elif solar_floor_w <= target + AGREEMENT_W:
            self.invalid = "insufficient-sun"
        elif ac_w < target - TOLERANCE or ac_w > self.ac + TOLERANCE:
            self.invalid = "unexpected-motion"
        elif self.ac - ac_w > self.rate * (stamp - self.stamp) / 1000 + AGREEMENT_W:
            self.invalid = "implausible-drop"
        else:
            if target + TOLERANCE < ac_w < self.intent.before - TOLERANCE:
                self.interior = True
            self.stamp, self.ac = stamp, ac_w

    def _site_issue(self, now: int, power: int) -> str | None:
        if self.invalid:
            return self.invalid
        if self.stamp == self.intent.sent:
            return "missing-site"
        if not 0 <= now - self.stamp <= MAX_SITE_GAP_MS:
            return "stale-site"
        if not self.interior:
            return "unobserved-descent"
        if (
            abs(self.ac - power) > AGREEMENT_W
            or abs(self.ac - self.intent.target) > TOLERANCE
        ):
            return "ac-disagreement"
        return None

    def observe(self, now: int, limit: int | None, power: int) -> str | None:
        command = self.intent
        if self.first is not None and limit != self.first:
            return "inconsistent-limit"
        if limit is None or limit not in (command.target, command.previous):
            return "foreign-limit"
        if self.first is not None and limit == command.previous:
            return "previous-limit"
        self.first = limit
        if (
            limit != command.target
            or limit >= command.previous
            or not 0 <= limit - power <= TOLERANCE
            or command.before - limit <= TOLERANCE
        ):
            self.last_good = None
            return None

        self.issue = self._site_issue(now, power)
        if self.issue:
            self.last_good = None
            return None
        if self.last_good is not None:
            previous, stamp = self.last_good
            if 1000 <= now - previous <= 3000 and self.stamp > stamp:
                self.last_good = now, self.stamp
                return "matched"
        self.last_good = now, self.stamp
        return None
