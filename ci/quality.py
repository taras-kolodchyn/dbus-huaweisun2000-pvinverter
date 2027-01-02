"""Enforce exact per-tree ratios from one coverage.py JSON report."""

import argparse
import json
from pathlib import Path

THRESHOLDS = {
    ("src", "statements"): 99,
    ("src", "branches"): 98,
    ("tools", "combined"): 95,
    ("tools", "branches"): 95,
}
Counts = tuple[int, int]
Report = dict[tuple[str, str], Counts]


def read_report(path: Path, *, check_files: bool) -> Report:
    data = json.loads(path.read_text())
    if data["meta"]["branch_coverage"] is not True:
        raise ValueError("Missing branch data")
    results: Report = {}
    for folder in ("src", "tools"):
        rows = {
            name: file["summary"]
            for name, file in data["files"].items()
            if name.startswith(folder + "/")
        }
        if check_files:
            expected = {f.as_posix() for f in Path(folder).rglob("*.py")}
            mismatch = expected.symmetric_difference(rows)
            if mismatch:
                raise ValueError(f"Coverage file mismatch: {sorted(mismatch)}")
        lines = covered = branches = taken = 0
        for name, row in rows.items():
            line_pair = row["covered_lines"], row["num_statements"]
            branch_pair = row["covered_branches"], row["num_branches"]
            for hits, total in (line_pair, branch_pair):
                if (
                    type(hits) is not int
                    or type(total) is not int
                    or not 0 <= hits <= total
                ):
                    raise ValueError(f"Invalid counts for {name}")
            covered += line_pair[0]
            lines += line_pair[1]
            taken += branch_pair[0]
            branches += branch_pair[1]
        if not lines or not branches:
            raise ValueError(f"No measurable statements or branches for {folder}")
        results[folder, "statements"] = covered, lines
        results[folder, "branches"] = taken, branches
        results[folder, "combined"] = covered + taken, lines + branches
    return results


def check(current: Report, previous: Report) -> bool:
    success = True
    print("| Scope | Metric | Covered | Rate | Δ (pp) | Minimum | Result |")
    print("|---|---|---:|---:|---:|---:|---|")
    for key, (hits, total) in current.items():
        rate = 100 * hits / total
        delta = "—"
        if key in previous:
            old_hits, old_total = previous[key]
            delta = f"{rate - 100 * old_hits / old_total:+.2f}"
        threshold = THRESHOLDS.get(key)
        minimum = "—"
        result = "report"
        if threshold is not None:
            minimum = f"{threshold}%"
            passed = hits * 100 >= threshold * total
            success &= passed
            result = "PASS" if passed else "FAIL"
        print(
            f"| {key[0]} | {key[1]} | {hits}/{total} | {rate:.2f}% | "
            f"{delta} | {minimum} | {result} |"
        )
    return success


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--previous", type=Path)
    args = parser.parse_args()
    previous: Report = {}
    if args.previous:
        try:
            previous = read_report(args.previous, check_files=False)
        except (KeyError, ValueError, TypeError, OSError) as error:
            print(f"Previous report unavailable: {error}\n")
    try:
        current = read_report(args.report, check_files=True)
    except (KeyError, ValueError, TypeError, OSError) as error:
        print(f"FAIL: {error}")
        return 1
    return int(not check(current, previous))


if __name__ == "__main__":
    raise SystemExit(main())
