"""Boundary types for path-indexed Venus samples and read-only register access."""

from typing import Any, Protocol

# The D-Bus schema has heterogeneous values, including dynamic per-phase keys.
Row = dict[str, Any]


class RangeReader(Protocol):
    def __call__(
        self, start_address: int, *, quantity: int, retries: int, retry_delay: float
    ) -> bytes: ...
