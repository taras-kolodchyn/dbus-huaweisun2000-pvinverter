"""Offline paired Shadow Mode comparison. No collection or device interfaces."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from analyze_ess_trial import read_events
from ess_source_recovery import SourceRecovery
from shadow_dynamics import GridRun
from shadow_quality import number

if TYPE_CHECKING:
    from shadow_dynamics import Dynamics
    from ess_watchdog import Plan
    from simulation_types import Row, ShadowSample, Windows


def overlaps_trial(
    windows: Windows,
    now: float,
    sample: ShadowSample | None,
    previous: float | None = None,
) -> bool:
    """Exclude any session touching the interval or any contributing read."""
    earliest = now if previous is None else previous
    if sample is not None:
        pv_time, _, pair, gx_time, _, _ = sample
        earliest = min(
            earliest, pv_time, pair.get("MeterTimestamp") or pv_time, gx_time
        )
    return any(now >= lo and (hi is None or earliest <= hi) for lo, hi in windows)


def trial_windows(directory: Path | None) -> list[tuple[float, float | None]]:
    """Exclude actual takeovers, not the entire window spent waiting for sun."""
    if directory is None:
        return []
    issues: list[str] = []
    events = read_events(Path(directory) / "controller.log", issues)
    if issues or not events:
        raise ValueError("Missing or invalid trial log")
    windows: list[tuple[float, float | None]] = []
    start = last = None
    for event in events:
        now = event.get("utc")
        if not number(now) or now <= 0 or (last is not None and now < last):
            raise ValueError("Invalid trial timestamps")
        if event.get("worker") == "test" and start is None:
            # Takeover starts before the worker connects. Include the last
            # logged ready event and the intervening driver shutdown.
            start = last if last is not None else now
        if "written" in event and start is None:
            raise ValueError("Missing start of trial session")
        if event.get("monitor") is True and start is not None:
            windows.append((start, now))
            start = None
        last = now
    if start is not None:
        windows.append((start, None))
    return windows


class DayRun(GridRun):
    """Preserve the lease across transfers. Integrate comparable grid time."""

    emergencies: Counter[str]
    previous_mode: str | None
    pending_cut: tuple[int, int] | None
    max_cut_s: int | None

    def __init__(self, config: Dynamics, gradient: float, ttl: int) -> None:
        super().__init__(config, gradient, False, ttl)
        self.pending_cut = self.max_cut_s = None
        self.previous_mode = None
        self.emergencies = Counter()

    def interrupt(self) -> None:
        if self.pending_cut is not None:
            self.counts["incomplete_cuts"] += 1
            self.pending_cut = None

    def disconnect(self) -> None:
        self.interrupt()
        self.context = self.previous_mode = None

    def decide(self, second: int, request: int | None, visible: int) -> Plan:
        if self.pending_cut and self.pv.limit != self.pending_cut[1]:
            self.interrupt()
        if self.source == "island" and not self.recovering:
            request = self.island_target
        plan = self.recovery.tick(
            second, request, visible, source=self.source, recovering=self.recovering
        )
        if plan.state == "grid-handoff":
            self.counts["handoffs"] += 1
        emergency = (
            plan.state
            if plan.state
            in (
                "island-hold",
                "island-zero",
                "generator-zero",
                "unknown-zero",
                "fallback",
                "conflict",
                "grid-check",
            )
            else None
        )
        if emergency != self.previous_mode and emergency:
            self.emergencies[emergency] += 1
        self.previous_mode = emergency
        cmd = plan.command_watts
        if cmd is not None and cmd != self.pv.limit:
            self.interrupt()
            if cmd < min(self.cap, self.available):
                self.pending_cut = (second, cmd)
        return plan

    def advance(self, end: int) -> None:
        super().advance(end)
        if self.pending_cut:
            tick, target = self.pending_cut
            if self.available < target:
                self.interrupt()
            elif self.cap <= target:
                self.counts["settled_cuts"] += 1
                self.max_cut_s = max(self.max_cut_s or 0, end - tick)
                self.pending_cut = None

    def add(self, now: float, sample: ShadowSample, row: Row) -> None:
        stamp, pv, pair, _, _, position = sample
        rating = int(pv["/Ac/MaxPower"])
        context = (position, rating)
        if context != self.context:
            self.disconnect()
            self.start(now, context)
            self.recovery = SourceRecovery(
                "day", rating, self.ttl, proposal_gap=6, grid_hold=30
            )
            self.source = None
            self.state = None
            self.grid_valid = False
        mode = (
            row["Mode"]
            if row["State"] in ("grid", "generator", "island", "recovering")
            else "unknown"
        )
        valid = row["State"] == "grid"
        end = round(now - self.origin)
        if self.tick >= 0:
            self._advance_interval(now, end, valid, row)
        self.last = now
        self.source = mode
        self.grid_valid = valid
        self.recovering = row["State"] == "recovering"
        self.island_target = row.get("Target")
        self.available = pv["/Ac/Power"]
        if valid:
            self.grid = pair["GridPower"]
            self.phases = tuple(pair[f"L{i}/GridPower"] for i in (1, 2, 3))
        if end > self.tick:
            target = row.get("Target")
            fresh = stamp != self.pair_stamp
            # Same-pair callbacks can tighten only. They cannot qualify a handoff.
            request = target if fresh else None
            if (
                not fresh
                and self.recovery.grid
                and target is not None
                and target < self.recovery.bound
            ):
                request = target
            self.plan(end, request)
            self.pair_stamp = stamp

    def _advance_interval(self, now: float, end: int, valid: bool, row: Row) -> None:
        dt = (now - self.last) / max(1, end - self.tick)

        def interval() -> None:
            if valid and self.grid_valid and row.get("IntervalSeconds"):
                self.integrate(dt)

        if end == self.tick:
            interval()
        while self.tick < end:
            interval()
            self.advance(self.tick + 1)
            if self.tick + 1 == end:
                break
            self.plan(self.tick + 1, None)

    def report(self) -> Row:
        base = super().report()
        base.update(
            policy="source",
            grid_rise_hold_s=30,
            emergency_count=sum(self.emergencies.values()),
            phase_export_by_line_wh=[
                round(self.energy[f"l{i}_export"] / 3600, 4) if self.covered else None
                for i in (1, 2, 3)
            ],
            emergency_entries=dict(self.emergencies),
            handoffs=self.counts["handoffs"],
            settled_cuts=self.counts["settled_cuts"],
            incomplete_cuts=self.counts["incomplete_cuts"]
            + int(self.pending_cut is not None),
            max_settling_s=self.max_cut_s,
        )
        return base


class DayReport:
    previous: str
    start: float | None
    last: float | None
    buckets: Counter[str]
    intervals: dict[str, float]

    def __init__(self, config: Dynamics, ttl: int, windows: Windows = ()) -> None:
        if len(config.gradients) != 1:
            raise ValueError("Daily comparison requires one gradient")
        self.config = config
        self.runs = {
            name: DayRun(config, config.gradients[0], ttl)
            for name in ("total", "per_phase")
        }
        self.windows = list(windows)
        self.start = self.last = None
        self.buckets = Counter()
        self.intervals = defaultdict(int)

    def excluded(
        self, now: float, last: float | None, sample: ShadowSample | None
    ) -> bool:
        # Neither a poll straddling the session nor a pre-recovery cached
        # meter/GX pair should seed the next replay segment.
        return overlaps_trial(self.windows, now, sample, last)

    def add(
        self,
        data: Row,
        sample: ShadowSample | None,
        output: Row,
        trial: bool,
        gap: bool,
    ) -> None:
        now = data["timestamp"]
        if self.start is None:
            self.start = now
        prev = self.last
        self.last = now
        state = data.get("shadow", {}).get("Victron/State")
        if trial:
            reason = "trial"
        elif data.get("error"):
            reason = "bus_unavailable"
        elif state == "idle" or data.get("pv", {}).get("Ac/Power") == 0:
            reason = "idle"
        elif sample is None or any(
            output[k]["State"] in ("out-of-order", "separate-input", "waiting")
            for k in self.runs
        ):
            reason = "unavailable"
        else:
            reason = "usable"
        self.buckets[reason] += 1
        if prev is not None:
            self.intervals["gap" if gap else self.previous] += now - prev
        self.previous = reason
        for name, run in self.runs.items():
            if gap or reason != "usable":
                run.disconnect()
            if reason == "usable" and sample is not None:
                run.add(now, sample, output[name])

    def report(self) -> Row:
        results = {k: r.report() for k, r in self.runs.items()}
        if results["total"]["covered_s"] != results["per_phase"]["covered_s"]:
            raise ValueError("Unequal grid coverage")
        assert self.last is not None and self.start is not None
        span = self.last - self.start
        return dict(
            start_utc=datetime.fromtimestamp(self.start, timezone.utc).isoformat(),
            end_utc=datetime.fromtimestamp(self.last, timezone.utc).isoformat(),
            response_delay_s=self.config.response_delay,
            readback_delay_s=self.config.readback_delay,
            span_s=round(span, 3),
            short_of_24h_s=round(max(0, 86400 - span), 3),
            trial_windows=self.windows,
            rows=dict(self.buckets),
            interval_s={k: round(v, 3) for k, v in self.intervals.items()},
            grid_compared_s=results["total"]["covered_s"],
            strategies=results,
        )


def daily_table(report: Row, trial_supplied: bool) -> str:
    """Render only modeled quantities. Missing evidence stays blank."""
    day = report["daily"]
    pair = [day["strategies"][key] for key in ("total", "per_phase")]

    def fmt(n: float | None) -> str:
        return "—" if n is None else str(n).replace(".", ",")

    lines = [
        "# Shadow Mode · моделювання за записом",
        "",
        f"Від {day['start_utc']} до {day['end_utc']}.",
        f"Тривалість {fmt(day['span_s'])} с. Спільний час у мережі "
        f"{fmt(day['grid_compared_s'])} с.",
        f"Темп {fmt(pair[0]['gradient_pct_s'])} %/с, "
        f"затримка AC {fmt(day['response_delay_s'])} с, "
        f"таймер {report['timer_s']} с.",
        "",
        "| Показник моделі | Total | Per Phase |",
        "| --- | ---: | ---: |",
    ]
    for label, key in (
        ("Обмежено генерацію, Вт·год", "curtailed_wh"),
        ("Додатковий імпорт, Вт·год", "additional_import_wh"),
        ("Експорт за сумою фаз, Вт·год", "net_export_wh"),
        ("Експорт L1 / L2 / L3, Вт·год", "phase_export_by_line_wh"),
        ("Команди Modbus", "commands"),
        ("З них поновлень", "renewals"),
        ("Входи в захисні стани", "emergency_count"),
        ("Повернення до мережевого керування", "handoffs"),
        ("Досягнуті зниження", "settled_cuts"),
        ("Незавершені зниження", "incomplete_cuts"),
        ("Максимальний час досягнення ліміту, с", "max_settling_s"),
    ):
        values = [row[key] for row in pair]
        cells = [
            " / ".join(map(fmt, v)) if isinstance(v, list) else fmt(v) for v in values
        ]
        lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
    rows = day["rows"]
    lines += [
        "",
        f"Без генерації або в очікуванні — {rows.get('idle', 0)} записів. "
        f"D-Bus недоступний — {rows.get('bus_unavailable', 0)}. "
        f"Інші непридатні — {rows.get('unavailable', 0)}. "
        f"Розриви понад 5 с охоплюють {fmt(day['interval_s'].get('gap', 0))} с.",
        (
            f"За журналом тесту виключено {rows.get('trial', 0)} записів."
            if trial_supplied
            else "Журнал тесту не надано. Перетин не перевірено."
        ),
        "",
        "Енергія врахована лише на спільних мережевих інтервалах. "
        "Команди й захисні стани враховано для всіх придатних джерел. "
        "Час реакції розраховано за моделлю для завершених знижень.",
    ]
    return "\n".join(lines)
