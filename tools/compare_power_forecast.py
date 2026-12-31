"""Matched AC-Out recovery trials using a synthetic ESS and no hardware."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ess_feedback import Feedback, VEBus, grid_import  # noqa: E402
from ess_forecast import evaluate, recovery_time  # noqa: E402
from ess_telemetry import Evidence  # noqa: E402
from quattro_balance import balance  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, DIAG, Supply  # noqa: E402
from simulate_grid_return import metrics  # noqa: E402


def trial(mode, rate, delay, shed, forecast):
    """Match the proposal schedule even when the two plants diverge."""
    model = PowerLimitModel(
        forecast=forecast,
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        gradient=rate,
        response_delay=delay,
        device_ttl=90,
        retained_limit=True,
    )
    rows = []
    targets = (225,) * 3

    def sample(t, pv, available):
        loads = (300, 300, 400) if shed and t >= 45 else (2000, 3000, 4000)
        flow = balance(mode, 1, loads, pv, targets, 16320)
        ve = VEBus(t, 1, flow.active_in, flow.output, targets, 16320)
        f = Feedback(
            t, 1, mode, pv, available, flow.grid, flow.battery, 50, True, True, ve
        )
        e = Evidence(t, (t,) * 3, flow.grid, sum(flow.grid), pv, t, 0, sum(loads))
        if t < 10:
            return Supply(t, 2, 0, True, evidence=e)
        rows.append(
            dict(
                t=t,
                source="grid",
                loads=loads,
                pv_w=pv,
                grid_w=flow.grid,
                battery_w=flow.battery,
                mppt_w=0,
            )
        )
        cap = max(0, int(pv + grid_import(mode, flow.grid) - f.setpoint))
        return Supply(t, 1, 1, True, grid_w=cap, evidence=e, feedback=f)

    for t in range(100):
        if t >= 10 and t % 5 == 1:
            model.request(5400 if t <= 21 else 9000)
        model.step(sample_site=sample, available=0 if t < 10 else 12000)
        if t >= 10:
            rows[-1].update(
                command=model.paths[DIAG + "CommandWatts"],
                observed=model.paths[DIAG + "ReadbackWatts"],
                request=model.paths[DIAG + "RequestWatts"],
                cap=model.paths[DIAG + "RecoveryCapWatts"],
                forecast=model.prediction,
            )
    return dict(
        **metrics(rows),
        recovery_s=None if shed else recovery_time(rows),
        prediction=evaluate(rows),
        rows=rows,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    pairs = []
    for mode in (1, 2):
        for rate in (0.5, 5):
            for delay in (1, 2, 4):
                for shed in (False, True):
                    pair = dict(mode=mode, rate=rate, delay_s=delay, shed=shed)
                    for name in ("baseline", "forecast"):
                        result = trial(mode, rate, delay, shed, name == "forecast")
                        if not args.trace:
                            del result["rows"]
                        pair[name] = result
                    pairs.append(pair)
    print(json.dumps(pairs, allow_nan=False))


if __name__ == "__main__":
    main()
