"""Compare two saved extended Shadow captures, without connecting to a GX."""

import argparse
from collections import Counter
import gzip
import json
import math
from pathlib import Path
import sys
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay_victron_shadow import Strategy, inputs, number  # noqa: E402
from shadow_daily import overlaps_trial, trial_windows  # noqa: E402
from shadow_quality import Quality, Timing  # noqa: E402


class Pairs:
    """A newer GX sample does not make a second independent Huawei poll."""

    def __init__(self):
        self.spans = []
        self.legacy = self.invalid = self.reused = self.conflicts = self.raises = 0
        self.reset()

    def reset(self):
        self.identity = self.data = self.limit = None

    def add(self, s, sample):
        if s.get("State") != "active":
            self.reset()
            return
        if not any(
            k in s
            for k in (
                "MeterTimestamp",
                "PvStartTimestamp",
                "Victron/GxTimestamp",
                "Victron/PairTimestamp",
                "PairIssue",
            )
        ):
            self.legacy += 1
            self.reset()
            return
        if sample is None or "MeterTimestamp" not in sample[2]:
            self.invalid += 1
            self.reset()
            return
        start, _, pair, gx, *_ = sample
        meter = pair["MeterTimestamp"]
        identity = start, meter
        limit = s.get("Victron/Limit")
        if identity == self.identity:
            self.reused += 1
            self.conflicts += int(pair != self.data)
            if number(limit) and number(self.limit) and limit > self.limit:
                self.raises += 1
        else:
            if self.identity and (
                start <= self.identity[0] or meter <= self.identity[1]
            ):
                self.conflicts += 1
            self.identity, self.data = identity, pair
            self.spans.append(max(start, meter, gx) - min(start, meter, gx))
        self.limit = limit

    def report(self):
        spans = sorted(self.spans)
        return dict(
            pairs=len(spans),
            reused_rows=self.reused,
            legacy_rows=self.legacy,
            invalid_rows=self.invalid,
            conflicting_rows=self.conflicts,
            raises_on_reuse=self.raises,
            over_3s=sum(t > 3 for t in spans),
            span_s=(
                dict(
                    p95=round(spans[math.ceil(0.95 * len(spans)) - 1], 3),
                    maximum=round(spans[-1], 3),
                )
                if spans
                else None
            ),
        )


def pct(a, b):
    return 100 * a / b if b else None


def cached_in_trial(windows, now, record, sample):
    # inputs() rejects torn and stale records before exposing their epochs.
    # Keep these out of statistics when they still reference a trial poll.
    shadow = record.get("shadow", {})
    if overlaps_trial(windows, now, sample):
        return True
    if shadow.get("State") not in ("active", "stale"):
        return False
    return any(
        number(t) and 0 < t <= now and overlaps_trial(windows, now, None, t)
        for t in (
            shadow.get(k)
            for k in (
                "MeterTimestamp",
                "PvStartTimestamp",
                "LastUpdateTimestamp",
                "Victron/PairTimestamp",
                "Victron/GxTimestamp",
            )
        )
    )


def summarize(lines, windows=()):
    quality = Quality()
    native = Strategy(None, 90)
    activity = {
        mode: {key: Timing() for key in ("pv", "meter", "gx")}
        for mode in ("generating", "idle")
    }
    counts = Counter()
    pairs = Pairs()
    previous = first = last = None
    generating = comparable = gap_s = 0
    excluded = cached = outages = 0
    for n, line in enumerate(lines, 1):
        try:
            record = json.loads(line)
            now = record["timestamp"]
            if (
                type(record["version"]) is not int
                or record["version"] != 1
                or not number(now)
                or not 0 < now < 253402300800
                or (last is not None and now <= last)
            ):
                raise ValueError("invalid version or timestamp")
            sample = inputs(record)
            if first is None:
                first = now
            dt = 0 if last is None else now - last
            gap = dt > 5 or overlaps_trial(windows, now, None, last)
            if dt > 5:
                gap_s += dt
            last = now
            if windows and cached_in_trial(windows, now, record, sample):
                excluded += 1
                cached += not overlaps_trial(windows, now, None)
                outages += "error" in record
                previous = None
                native.reset()
                pairs.reset()
                continue
            if gap:
                native.reset()
                pairs.reset()
            s = record.get("shadow", {})
            pv = record.get("pv", {})
            power = pv.get("Ac/Power")
            mode = "unknown"
            if pv.get("Connected") == 1 and number(power):
                mode = "generating" if power > 0 else "idle"
            counts[mode] += 1
            if mode in activity:
                for key, stamp in (
                    ("pv", pv.get("Diagnostics/LastUpdateTimestamp")),
                    ("meter", s.get("MeterTimestamp", s.get("LastUpdateTimestamp"))),
                    (
                        "gx",
                        s.get(
                            "Victron/GxTimestamp", s.get("Victron/LastUpdateTimestamp")
                        ),
                    ),
                ):
                    activity[mode][key].add(now, stamp, gap or previous != mode)
            pairs.add(s, sample)
            before = quality.comparison.valid
            quality.add(record, native.step(now, sample, 0), gap or previous is None)
            if mode == previous == "generating" and not gap:
                generating += dt
                comparable += quality.comparison.valid - before
            previous = mode
        except (AttributeError, KeyError, ValueError, TypeError, OverflowError) as e:
            raise ValueError(f"Invalid capture at line {n}") from e
    if first is None:
        raise ValueError("Empty capture")
    overlap = sum(
        max(0, min(hi if hi is not None else last, last) - max(lo, first))
        for lo, hi in windows
    )
    return dict(
        start=first,
        end=last,
        span_s=round(last - first, 3),
        rows=n,
        gap_s=round(gap_s, 3),
        activity_rows=dict(counts),
        trial=dict(
            rows=excluded,
            cached_rows=cached,
            outages=outages,
            overlap_s=round(overlap, 3),
            open=any(hi is None for _, hi in windows),
        ),
        precision=pairs.report(),
        activity={
            m: {k: t.report() for k, t in a.items()} for m, a in activity.items()
        },
        generating_s=round(generating, 3),
        comparable_generating_s=round(comparable, 3),
        coverage_pct=pct(comparable, generating),
        match_pct=pct(quality.matches, quality.comparable),
        quality=quality.report() if quality.first is not None else None,
    )


def compare(a, b):
    def delta(key):
        if a[key] is not None and b[key] is not None:
            return round(b[key] - a[key], 5)

    def count_change(category, key):
        # An idle-only prefix cannot show an improvement in error counts.
        if a["match_pct"] is not None and b["match_pct"] is not None:
            return b["quality"][category].get(key, 0) - a["quality"][category].get(
                key, 0
            )

    precise = b["precision"]
    q = b["quality"] or {}
    sufficient = (
        a["end"] < b["start"]
        and precise["pairs"] >= 10
        and all(
            86395 <= x["span_s"] <= 86405
            and x["gap_s"] <= 0.01 * x["span_s"]
            and x["rows"] >= 0.95 * x["span_s"]
            and x["match_pct"] is not None
            and x["comparable_generating_s"] >= 300
            and not x["trial"]["open"]
            for x in (a, b)
        )
    )
    checks = dict(
        full_comparison=sufficient,
        coverage_preserved=delta("coverage_pct") is not None
        and delta("coverage_pct") >= 0,
        no_extra_gaps=b["gap_s"] <= a["gap_s"],
        no_extra_unknown=b["activity_rows"].get("unknown", 0)
        <= a["activity_rows"].get("unknown", 0),
        match_at_least_99_9=b["match_pct"] is not None and b["match_pct"] >= 99.9,
        no_limit_mismatch=not q.get("mismatches", {}).get("Limit"),
        no_reduction_mismatch=not q.get("mismatches", {}).get("Reduction"),
        no_unclassified_stale=not q.get("stale_reasons", {}).get("unclassified"),
        consistent_pairs=not any(
            precise[k]
            for k in (
                "legacy_rows",
                "invalid_rows",
                "conflicting_rows",
                "raises_on_reuse",
                "over_3s",
            )
        ),
    )
    verdict = (
        "insufficient-data"
        if not sufficient
        else "pass" if all(checks.values()) else "review"
    )
    return dict(
        verdict=verdict,
        checks=checks,
        delta_mismatch_rows={
            k: count_change("mismatches", k) for k in ("Target", "Limit", "Reduction")
        },
        delta_unclassified_stale=count_change("stale_reasons", "unclassified"),
        delta_match_pp=delta("match_pct"),
        delta_coverage_pp=delta("coverage_pct"),
        delta_generating_s=delta("generating_s"),
    )


def load_capture(path, trial):
    with (gzip.open if path.suffix == ".gz" else open)(
        path, "rt", encoding="utf-8"
    ) as f:
        return summarize(f, trial_windows(trial))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("previous", "current"):
        parser.add_argument(key, type=Path)
        parser.add_argument("--" + key + "-trial-dir", type=Path)
    args = parser.parse_args()
    try:
        a = load_capture(args.previous, args.previous_trial_dir)
        b = load_capture(args.current, args.current_trial_dir)
        print(
            json.dumps(
                dict(previous=a, current=b, comparison=compare(a, b)),
                indent=2,
                allow_nan=False,
            )
        )
    except (OSError, EOFError, zlib.error, ValueError) as e:
        parser.error(str(e))


if __name__ == "__main__":
    main()
