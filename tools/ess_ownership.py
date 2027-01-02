"""Opt-in arbitration for a single private ESS laboratory session."""


class Ownership:
    """Bind to one unique bus name. A blocked session cannot self-authorize."""

    owner: str | None
    previous: int | None
    deadline: int | None
    reason: str | None

    def __init__(self, ceiling: int, confirmation_s: int) -> None:
        self.expected = ceiling
        self.confirmation_s = confirmation_s
        self.owner = self.previous = self.deadline = None
        self.reason = None

    def stop(self, reason: str) -> None:
        self.reason = self.reason or reason

    def update(self, owner: str | None) -> None:
        if self.reason:
            return
        if not isinstance(owner, str) or not owner.startswith(":"):
            if self.owner is not None:
                self.stop("owner-lost")
        elif self.owner is None:
            self.owner = owner
        elif self.owner != owner:
            self.stop("owner-replaced")

    def authorize(self, sender: str | None) -> bool:
        if self.owner is None or self.reason:
            return False
        if sender != self.owner:
            self.stop("foreign-sender")
            return False
        return True

    def observe(self, now: int, readback: int | None) -> None:
        if readback is None:
            if self.owner is not None:
                self.stop("ambiguous-link")
        elif type(readback) is not int:
            self.stop("invalid-limit")
        elif readback == self.expected:
            self.previous = self.deadline = None
        elif self.deadline is None or readback != self.previous:
            self.stop("foreign-limit")
        elif now >= self.deadline:
            self.stop("ambiguous-confirmation")

    def sent(self, now: int, watts: int, result: str) -> None:
        if result != "ack":
            self.stop("ambiguous-command")
        elif watts != self.expected:
            self.previous, self.expected = self.expected, watts
            self.deadline = now + self.confirmation_s

    @property
    def state(self) -> str:
        if self.reason:
            return self.reason
        if self.owner is None:
            return "waiting-owner"
        return "confirming" if self.deadline is not None else "bound"

    @property
    def blocked(self) -> bool:
        return self.reason is not None or self.owner is None
