"""Synthetic grid returns with the AC-Out source guard. No equipment or I/O."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Iterable
    from ess_site import Point
    from quattro_balance import Flow
    from simulation_types import Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_site import point, PROFILES  # noqa: E402
from ess_feedback import Feedback, VEBus, grid_import  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import QuattroBank, PHASES, DC_V, CAPACITY_WS  # noqa: E402
from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy  # noqa: E402
from simulate_dbus_power_limit import DIAG, PowerLimitModel, Supply  # noqa: E402

SECONDS = 190
POLICIES = ("mppt", "ac", "adaptive")
SOURCES = {"grid": (1, 1), "island": (240, 240), "generator": (2, 0)}


def source(t: int) -> str:
    if 5 <= t < 10:
        return "generator"
    if 20 <= t < 24 or 28 <= t < 32 or 125 <= t < 130:
        return "island"
    return "grid"


def inputs(t: int) -> Point:
    return point("return", t)


def prepare(bank: QuattroBank, t: int, x: Point, pv: float, policy: str) -> None:
    if source(t) != "grid":
        bank.last_loss = t + 1
        bank.pending.clear()
    # Temporarily favor slow-to-curtail AC when simultaneous generation
    # would exhaust the DC charge budget. Use measured AC, never future sun.
    if policy == "adaptive":
        room = min(x.ccl * DC_V, max(0, CAPACITY_WS - bank.energy_ws))
        bank.priority = "ac" if x.mppt and pv + x.mppt > sum(x.loads) + room else "mppt"
    else:
        bank.priority = policy


def snapshot(
    t: int, bank: QuattroBank, x: Point, flow: Flow, f: Feedback, policy: str
) -> Supply:
    # While AC ramps down, adaptive can shed DC, but still reserves the
    # available MPPT charging budget when setting the next Huawei ceiling.
    reserve = min(bank.charge_limit, x.mppt) if policy != "ac" else 0
    evidence = Evidence(
        t,
        (t,) * 3,
        flow.grid,
        sum(flow.grid),
        sum(x.loads) - sum(flow.output),
        t,
        bank.charge_limit,
        # Keep non-integer loads visible to Evidence rather than rounding them.
        cast(int, sum(x.loads)),
        flow.mppt,
        reserve,
    )
    cap = max(0, int(f.pv + grid_import(f.mode, flow.grid) - f.setpoint))
    return Supply(
        t,
        *SOURCES[source(t)],
        x.connected,
        island_w=0,
        grid_w=cap,
        evidence=evidence,
        feedback=f,
    )


def record(t: int, bank: QuattroBank, flow: Flow, pv: float, paths: Row) -> Row:
    x = inputs(t)
    return dict(
        t=t,
        source=source(t),
        loads=x.loads,
        available_w=x.available,
        pv_w=pv,
        grid_w=flow.grid if source(t) == "grid" else None,
        battery_w=flow.battery,
        ccl_w=bank.charge_limit,
        dcl_w=bank.discharge_limit,
        mppt_w=flow.mppt,
        priority=bank.priority,
        soc=bank.soc,
        error_w=flow.error,
        command=paths[DIAG + "CommandWatts"],
        request=paths[DIAG + "RequestWatts"],
        observed=paths[DIAG + "ReadbackWatts"],
        state=paths[DIAG + "State"],
        evidence=paths[DIAG + "Evidence"],
        cap=paths[DIAG + "RecoveryCapWatts"],
        recovering=paths[DIAG + "Recovering"],
    )


def metrics(rows: list[Row]) -> Row:
    grid = [r for r in rows if r["source"] == "grid"]

    def wh(values: Iterable[float]) -> float:
        return round(sum(values) / 3600, 4)

    export = [max(0, -sum(r["grid_w"])) for r in grid]
    return dict(
        grid_seconds=len(grid),
        peak_export_w=round(max(export, default=0), 2),
        export_wh=wh(export),
        export_seconds=sum(w > 1 for w in export),
        phase_export_wh=[wh(max(0, -r["grid_w"][i]) for r in grid) for i in range(3)],
        import_wh=wh(max(0, sum(r["grid_w"])) for r in grid),
        discharge_wh=wh(max(0, -r["battery_w"]) for r in grid),
        charge_wh=wh(max(0, r["battery_w"]) for r in grid),
        pv_wh=wh(r["pv_w"] for r in grid),
        mppt_wh=wh(r["mppt_w"] for r in grid),
        commands=sum(r["command"] is not None for r in rows),
    )


def report(rows: list[Row], mode: int, rate: float, policy: str, soc: float) -> Row:
    sections = {}
    events = PROFILES["return"]
    for i, (start, label, _) in enumerate(events):
        end = events[i + 1][0] if i + 1 < len(events) else len(rows)
        sections[label] = metrics(rows[start:end])
    return dict(
        mode=mode,
        rate=rate,
        policy=policy,
        start_soc=soc,
        **metrics(rows),
        events=sections,
        rows=rows,
    )


def run(
    mode: int,
    rate: float,
    policy: str,
    soc: float = 85,
    *,
    forecast: bool = False,
    adaptive: bool = False,
) -> Row:
    """Repeatable synthetic requests, distinct from the stock controller run."""
    m = PowerLimitModel(
        ModelConfig(
            plant=PlantConfig(
                gradient=rate, retained_limit=True, device_ttl=90, response_delay=2
            ),
            policy=RecoveryPolicy.checked(forecast=forecast, adaptive=adaptive),
        )
    )
    bank = QuattroBank(soc)
    rows = []

    def sample(t: int, pv: float, available: float) -> Supply:
        x = inputs(t)
        prepare(bank, t, x, pv, policy)
        if source(t) == "grid":
            for path in PHASES:
                bank.receive(t, path, 225)
        flow = bank.step(
            t,
            mode,
            1,
            x.loads,
            pv,
            ccl=x.ccl,
            dcl=x.dcl,
            mppt=x.mppt,
            connected=x.connected,
        )
        ve = (
            VEBus(
                t,
                1,
                flow.active_in,
                flow.output,
                bank.commands[-1][1],
                bank.discharge_limit,
                bank.charge_limit,
                x.mppt,
                bank.priority,
            )
            if bank.active
            else None
        )
        f = Feedback(
            t,
            1,
            mode,
            pv,
            available,
            flow.grid,
            flow.battery,
            50,
            source(t) == "grid",
            bank.active,
            ve,
        )
        frames.append(flow)
        return snapshot(t, bank, x, flow, f, policy)

    frames: list[Flow] = []
    for t in range(SECONDS):
        x = inputs(t)
        if t % 5 == 1:
            m.request(14000)
        m.step(sample_site=sample, available=x.available)
        assert m.pv is not None
        rows.append(record(t, bank, frames[-1], m.pv["/Ac/Power"], m.paths))
        if forecast:
            rows[-1]["forecast"] = m.prediction
        if adaptive and m.adaptive is not None:
            rows[-1].update(m.adaptive.diagnostics(m.paths[DIAG + "ForecastReason"]))
    result = report(rows, mode, rate, policy, soc)
    if forecast:
        from ess_forecast import evaluate

        result["prediction"] = evaluate(rows)
    return result


def full_shed(mode: int, rate: float) -> Row:
    """Matched 12 to 1 kW grid step. Full battery and pass-through converters."""
    model = PowerLimitModel(
        ModelConfig(
            plant=PlantConfig(
                gradient=rate, retained_limit=True, device_ttl=90, response_delay=2
            ),
            policy=RecoveryPolicy.checked(),
        )
    )
    bank = QuattroBank(100)
    rows = []
    for t in range(92):
        pv = model.inverter.power
        loads = (4000,) * 3 if t < 2 else (300, 300, 400)
        flow = bank.step(t, mode, 1, loads, pv, ccl=200, mppt=4000)
        f = Feedback(
            t,
            1,
            mode,
            pv,
            12000,
            flow.grid,
            flow.battery,
            50 if t >= 2 else 0,
            True,
            False,
        )
        e = Evidence(
            t,
            (t,) * 3,
            flow.grid,
            sum(flow.grid),
            sum(loads) - sum(flow.output),
            t,
            bank.charge_limit,
            sum(loads),
            flow.mppt,
        )
        cap = max(0, int(pv + grid_import(mode, flow.grid) - f.setpoint))
        if t % 5 == 1:
            model.request(12000)
        model.step(supply=Supply(t, 1, 1, True, grid_w=cap, evidence=e, feedback=f))
        if t >= 2:
            rows.append(
                dict(
                    source="grid",
                    grid_w=flow.grid,
                    pv_w=pv,
                    battery_w=flow.battery,
                    mppt_w=flow.mppt,
                    command=model.paths[DIAG + "CommandWatts"],
                )
            )
    return dict(mode=mode, rate=rate, first_cut_w=rows[0]["command"], **metrics(rows))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--full-shed", action="store_true")
    parser.add_argument("--forecast", action="store_true")
    parser.add_argument(
        "--adaptive",
        action="store_true",
        help="Enable reserve and response history with forecasting",
    )
    args = parser.parse_args()
    if args.adaptive:
        args.forecast = True
    if args.full_shed and args.forecast:
        parser.error("The full-shed fixture has no grid recovery")
    if args.full_shed:
        print(
            json.dumps(
                [full_shed(m, r) for m in (1, 2) for r in (0.5, 5)], allow_nan=False
            )
        )
        return
    results = []
    for soc in (85, 100):
        for mode in (1, 2):
            for rate in (0.5, 5):
                for policy in POLICIES:
                    r = run(
                        mode,
                        rate,
                        policy,
                        soc,
                        forecast=args.forecast,
                        adaptive=args.adaptive,
                    )
                    if not args.trace:
                        del r["rows"]
                    results.append(r)
    print(json.dumps(results, allow_nan=False))


if __name__ == "__main__":
    main()
