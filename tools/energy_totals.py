"""Accumulate signed energy and durations without rounding fractional samples."""

from collections.abc import Mapping


class Totals(dict[str, float]):
    """Missing channels read as zero without inserting keys in the report."""

    def __missing__(self, key: str) -> float:
        return 0

    def add(self, values: Mapping[str, float]) -> None:
        for key, value in values.items():
            self[key] += value
