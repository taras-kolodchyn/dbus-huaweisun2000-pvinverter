"""Run the mixed-source AC-Out profile against the pinned private Venus controller."""

import argparse
import json
import time

from check_venus_controller import BUILD, HUB, LOADS, Site, controller
from check_venus_recovery import TransferSite
from quattro_balance import PHASES
from simulate_dbus_power_limit import DIAG, power_limit_lab
import simulate_grid_return as trial


class DynamicSite(TransferSite):
    def __init__(self, mode, policy, soc):
        super().__init__(mode, 1, LOADS, quattro=True, scenario="return", soc=soc)
        self.policy = policy
        self.rows = []

    def sample(self, second, power, available):
        trial.prepare(self.bank, second, trial.inputs(second), power, self.policy)
        f = Site.sample(self, second, power, available)
        self.input_state = trial.snapshot(
            second, self.bank, self.input, self.frames[-1], f, self.policy
        )
        return self.input_state

    def publish(self, model):
        super().publish(model)
        self.rows.append(
            trial.record(
                model.second,
                self.bank,
                self.frames[-1],
                model.pv["/Ac/Power"],
                model.paths,
            )
        )
        if model.forecast:
            self.rows[-1]["forecast"] = model.prediction
        if model.adaptive:
            self.rows[-1].update(
                model.adaptive.diagnostics(model.paths[DIAG + "ForecastReason"])
            )


def check(mode, rate, policy, soc, forecast=False, adaptive=False):
    site = DynamicSite(mode, policy, soc)
    with power_limit_lab(
        site=site,
        modbus=True,
        source_policy=True,
        dongle_guard=True,
        check_inputs=True,
        forecast=forecast,
        adaptive=adaptive,
        device_ttl=90,
        gradient=rate,
        response_delay=2,
        retained_limit=True,
    ) as (item, step):
        step(available=trial.inputs(0).available)
        with controller(site.address) as proc:
            start = time.monotonic()
            for t in range(1, trial.SECONDS):
                time.sleep(max(0, start + t - time.monotonic()))
                assert proc.poll() is None
                audit = step(available=trial.inputs(t).available)
            senders = (
                {s for s, _ in site.calls}
                | site.phase_senders
                | {site.client.get_name_owner(HUB)}
            )
            for s in senders:
                pid = site.client.call_blocking(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "GetConnectionUnixProcessID",
                    "s",
                    (s,),
                    timeout=2,
                )
                assert pid == proc.pid
            assert item(DIAG + "Transport").GetValue(timeout=2) == "loopback"
    rows = site.rows
    assert len(rows) == trial.SECONDS and site.calls and site.phase_senders
    assert all(site.bank.counts[p] for p in PHASES)
    assert any(r["state"] == "grid-handoff" for r in rows)
    assert sum(r["command"] is not None for r in rows) == audit["accepted"]
    for r in rows:
        assert abs(r["error_w"]) < 1e-6 and r["pv_w"] <= r["available_w"]
        assert r["state"] not in ("conflict", "ac-stalled", "ac-rising")
        if adaptive:
            assert r["reason"]
            if r["source"] != "grid" or r["evidence"] != "valid":
                assert r["reserve_w"] is None
            if r.get("forecast"):
                assert r["reason"] == "forecast" and r["response"]["up"]["count"]
        cmd = r["command"]
        if r["source"] != "grid" or r["evidence"] != "valid":
            assert cmd in (None, 0), r
        if cmd is not None and cmd > r["observed"]:
            assert cmd <= min(r["request"], r["cap"]), r
            if r["state"] != "grid-handoff":
                assert r["pv_w"] == r["observed"], r
                if forecast and r["forecast"]:
                    assert cmd - r["observed"] == r["forecast"]["step_w"] <= 3000, r
                else:
                    assert cmd - r["observed"] <= 600, r
    result = dict(
        build=BUILD,
        requests=site.requests,
        **trial.report(rows, mode, rate, policy, soc),
    )
    if forecast:
        from ess_forecast import evaluate

        result["prediction"] = evaluate(rows)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=(1, 2), required=True)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), required=True)
    parser.add_argument("--priority", choices=trial.POLICIES, default="adaptive")
    parser.add_argument("--soc", type=int, choices=(85, 100), default=85)
    parser.add_argument("--forecast", action="store_true")
    parser.add_argument("--adaptive", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            check(
                args.mode,
                args.gradient,
                args.priority,
                args.soc,
                args.forecast or args.adaptive,
                args.adaptive,
            ),
            allow_nan=False,
        )
    )
