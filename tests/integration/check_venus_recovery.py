"""Source transfers on the isolated beta22 bus. No hardware or external clients."""

import argparse
from dataclasses import replace
import json
import time

from check_venus_controller import (
    BUILD,
    HUB,
    LOADS,
    SETPOINT,
    Site,
    controller,
    expected,
)
from simulate_dbus_power_limit import DIAG, LIMIT, Supply, power_limit_lab
from ess_telemetry import Evidence
from quattro_balance import PHASES


def snapshot(t):
    # Full battery, no charge allowance. The grid is on input 2.
    if 12 <= t < 20:
        return Supply(t, 240, 240, t < 18, 3000)
    if 20 <= t < 27:
        return Supply(t, 2, 0, True)
    if 27 <= t < 30:
        return Supply(t, 1, 0, True)
    return Supply(t, 1, 1, True)


class TransferSite(Site):
    stale_at = 55
    meter_only = False

    def sample(self, second, power, available):
        self.input_state = snapshot(second)
        self.loads = (1000,) * 3 if 12 <= second < 30 else LOADS
        self.input = replace(
            self.input, loads=self.loads, connected=self.input_state.bms
        )
        if self.bank:
            if self.input_state.source != 1 or self.input_state.active != 1:
                # Grid phase targets are not applicable to island/generator operation.
                self.bank.last_loss = second + 1
                self.bank.pending.clear()
        feedback = super().sample(second, power, available)
        flow = self.frames[-1]
        headroom = sum(flow.grid) if self.mode == 1 else 3 * min(flow.grid)
        evidence = None
        if self.bank:
            evidence = Evidence(
                second,
                (second, second - 1 if second == self.stale_at else second, second),
                flow.grid,
                sum(flow.grid),
                sum(self.loads) - sum(flow.output),
                second,
                self.bank.charge_limit,
                sum(self.loads),
            )
        # Matched measurements, full battery, zero MPPT and no charge allowance.
        self.supply = replace(
            self.input_state,
            grid_w=max(0, int(power + headroom - SETPOINT)),
            island_w=max(0, int(power + sum(flow.output))),
            evidence=evidence,
            feedback=None if self.meter_only else feedback,
        )
        return self.supply

    def publish(self, model):
        super().publish(model)
        self.prediction = model.prediction
        supply = self.input_state
        self.system["/Ac/ActiveIn/Source"] = supply.source
        self.ve["/Ac/ActiveIn/ActiveInput"] = supply.active
        self.battery["/Connected"] = int(supply.bms)
        if supply.source != 1 or supply.active != 1:
            with self.grid:
                self.grid["/Ac/Power"] = 0
                for i in range(1, 4):
                    for key in ("Power", "Current"):
                        self.grid[f"/Ac/L{i}/{key}"] = 0
        if supply.source == 240:
            with self.ve:
                self.ve["/Ac/ActiveIn/P"] = 0
                for i in range(1, 4):
                    for key in ("P", "I"):
                        self.ve[f"/Ac/ActiveIn/L{i}/{key}"] = 0


def recovery_energy(rows, start, end):
    """Integrate samples on the same [start, end) window for both policies."""
    window = rows[start:end]
    if len(window) != end - start or any(
        r["t"] != t or r["mode"] != "grid" or r["evidence"] != "valid"
        for t, r in enumerate(window, start)
    ):
        raise ValueError("Incomplete grid recovery window")

    def wh(values):
        return round(sum(values) / 3600, 4)

    return dict(
        start_s=start,
        end_s=end,
        discharge_wh=wh(max(0, -r["battery_w"]) for r in window),
        pv_wh=wh(r["ac"] for r in window),
        import_wh=wh(max(0, sum(r["grid_w"])) for r in window),
        export_wh=wh(max(0, -sum(r["grid_w"])) for r in window),
        phase_export_wh=[wh(max(0, -r["grid_w"][i]) for r in window) for i in range(3)],
        commands=sum(r["command"] is not None for r in window),
    )


def check(mode, modbus=False, *, meter_only=False, recovery_seconds=25, forecast=False):
    from ve_utils import unwrap_dbus_value

    site = TransferSite(mode, 1, LOADS, quattro=modbus)
    site.stale_at = stale = 30 + recovery_seconds
    site.meter_only = meter_only
    rows = []
    with power_limit_lab(
        site=site,
        source_policy=True,
        modbus=modbus,
        dongle_guard=modbus,
        check_inputs=modbus,
        forecast=forecast,
        device_ttl=90,
        gradient=5,
        response_delay=2,
        retained_limit=True,
    ) as (item, step):

        def read(path):
            return unwrap_dbus_value(item(path).GetValue(timeout=2))

        def poll(t):
            if modbus:
                event = {
                    15: ("dongle-restart", 1),
                    stale + 2: ("dongle-restart", 1),
                    stale + 3: ("replace-device", 1234),
                }.get(t)
                audit = step(dongle_event=event, lost_ack=t == 12)
            else:
                step(reboot=t == 15)
            rows.append(
                dict(
                    t=t,
                    mode=read(DIAG + "Supply"),
                    state=read(DIAG + "State"),
                    command=read(DIAG + "CommandWatts"),
                    limit=read(LIMIT),
                    request=read(DIAG + "RequestWatts"),
                )
            )
            if modbus:
                rows[-1].update(
                    accepted=audit["accepted"],
                    result=read(DIAG + "Result"),
                    ac=read("/Ac/Power"),
                    evidence=read(DIAG + "Evidence"),
                    observed=read(DIAG + "ReadbackWatts"),
                )
                if forecast:
                    rows[-1]["forecast"] = site.prediction
                    rows[-1]["forecast_step_w"] = read(DIAG + "ForecastStepWatts")
                if rows[-1]["mode"] == "grid":
                    frame = site.frames[-1]
                    rows[-1].update(
                        grid_w=frame.grid,
                        battery_w=frame.battery,
                        grid_cap_w=site.supply.grid_w,
                        recovery_cap_w=read(DIAG + "RecoveryCapWatts"),
                        phase_control=site.bank.active,
                    )

        poll(0)
        with controller(site.address) as proc:
            start = time.monotonic()
            for t in range(1, stale + 6):
                time.sleep(max(0, start + t - time.monotonic()))
                assert proc.poll() is None
                poll(t)
            senders = {sender for sender, _ in site.calls}
            assert senders
            senders.update(site.phase_senders)
            senders.add(site.client.get_name_owner(HUB))
            for name in senders:
                pid = site.client.call_blocking(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "GetConnectionUnixProcessID",
                    "s",
                    (name,),
                    timeout=2,
                )
                assert pid == proc.pid
        result = dict(
            build=BUILD,
            mode=mode,
            requests=site.requests,
            rows=rows,
            handoff=next((r["t"] for r in rows if r["state"] == "grid-handoff"), None),
        )
        assert [v for _, v in site.calls] == [r["watts"] for r in site.requests], result
        if modbus:
            from ess_forecast import evaluate, recovery_time

            result["recovery_s"] = recovery_time(rows[30:stale])
            if forecast:
                result["prediction"] = evaluate(
                    [dict(r, pv_w=r["ac"]) for r in rows[30:stale]]
                )
            assert read(DIAG + "Transport") == "loopback"
            assert site.phase_senders and site.bank.active_ticks
            assert all(site.bank.counts[p] for p in PHASES)
            assert max(abs(f.error) for f in site.frames) < 1e-6
            assert rows[12]["result"] == "lost-ack"
            assert rows[13]["observed"] == 3000 and rows[13]["command"] is None
            assert rows[13]["ac"] == rows[12]["ac"] > 3000
            assert rows[20]["mode"] == "generator"
            assert all(r["observed"] == 0 for r in rows[20:27])
            assert (
                rows[stale]["evidence"] == "stale-phase" and rows[stale]["command"] == 0
            )
            assert rows[stale + 1]["observed"] == 0
            assert all(
                r["command"] is None and r["limit"] is None for r in rows[stale + 2 :]
            )
            assert rows[stale + 3]["state"] == "identity-mismatch"
            assert sum(r["command"] is not None for r in rows) == rows[-1]["accepted"]
            result.update(
                transport="loopback",
                policy=(
                    "forecast"
                    if forecast
                    else ("meter-only" if meter_only else "ac-output")
                ),
                recovery=recovery_energy(rows, 30, stale),
                last_minute=(
                    recovery_energy(rows, stale - 60, stale)
                    if recovery_seconds >= 60
                    else None
                ),
                phase_calls=site.bank.counts,
                active_ticks=site.bank.active_ticks,
            )
        assert any(r["accepted"] and r["tick"] < 11 for r in site.requests), result
        assert rows[12]["command"] == 3000, result
        assert rows[15]["limit"] is None and rows[16]["state"] == "checking", result
        assert rows[18]["command"] == 0, result
        assert all(r["command"] in (None, 0) for r in rows[18:30]), result
        assert all(r["limit"] == 0 for r in rows[19:31]), result
        assert not any(r["state"] == "conflict" for r in rows), result
        handoff = result["handoff"]
        assert handoff and 32 <= handoff < 60, result
        assert all(not r["command"] for r in rows[30:handoff]), result
        assert 0 < rows[handoff]["command"] <= expected(mode, 1, LOADS), result
        assert rows[handoff + 1]["limit"] == rows[handoff]["command"], result
        if modbus:
            for r in rows[handoff:stale]:
                cmd = r["command"]
                if cmd is not None and cmd > r["observed"]:
                    assert r["request"] is not None
                    assert cmd <= min(r["request"], r["recovery_cap_w"])
                    if r["t"] > handoff:
                        assert r["ac"] == r["observed"]
                        step_w = cmd - r["observed"]
                        if forecast and r["forecast_step_w"] is not None:
                            assert step_w == r["forecast_step_w"] <= 3000
                        else:
                            assert step_w <= 600
            if not meter_only:
                assert rows[handoff]["command"] > rows[handoff]["grid_cap_w"]
                assert result["recovery"]["export_wh"] == 0
                if mode == 2:
                    assert not any(result["recovery"]["phase_export_wh"])
        assert all(
            not r["accepted"] for r in site.requests if 12 <= r["tick"] < 30
        ), result
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=(1, 2), default=1)
    parser.add_argument("--modbus", action="store_true")
    parser.add_argument("--meter-only", action="store_true")
    parser.add_argument("--recovery-seconds", type=int, choices=(25, 90), default=25)
    parser.add_argument("--forecast", action="store_true")
    args = parser.parse_args()
    if args.forecast and (not args.modbus or args.meter_only):
        parser.error("Use --forecast only with --modbus and AC output feedback")
    if not args.modbus and (args.meter_only or args.recovery_seconds != 25):
        parser.error("Recovery comparisons require --modbus")
    print(
        json.dumps(
            check(
                args.mode,
                args.modbus,
                meter_only=args.meter_only,
                forecast=args.forecast,
                recovery_seconds=args.recovery_seconds,
            ),
            allow_nan=False,
        )
    )
