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
        super().sample(second, power, available)
        flow = self.frames[-1]
        headroom = sum(flow.grid) if self.mode == 1 else 3 * min(flow.grid)
        evidence = None
        if self.bank:
            evidence = Evidence(
                second,
                (second, second - 1 if second == 55 else second, second),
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
        )
        return self.supply

    def publish(self, model):
        super().publish(model)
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


def check(mode, modbus=False):
    from ve_utils import unwrap_dbus_value

    site = TransferSite(mode, 1, LOADS, quattro=modbus)
    rows = []
    with power_limit_lab(
        site=site,
        source_policy=True,
        modbus=modbus,
        dongle_guard=modbus,
        check_inputs=modbus,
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
                    57: ("dongle-restart", 1),
                    58: ("replace-device", 1234),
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
                if rows[-1]["mode"] == "grid":
                    frame = site.frames[-1]
                    rows[-1].update(
                        grid_w=frame.grid,
                        battery_w=frame.battery,
                        grid_cap_w=site.supply.grid_w,
                        phase_control=site.bank.active,
                    )

        poll(0)
        with controller(site.address) as proc:
            start = time.monotonic()
            for t in range(1, 61):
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
            assert read(DIAG + "Transport") == "loopback"
            assert site.phase_senders and site.bank.active_ticks
            assert all(site.bank.counts[p] for p in PHASES)
            assert max(abs(f.error) for f in site.frames) < 1e-6
            assert rows[12]["result"] == "lost-ack"
            assert rows[13]["observed"] == 3000 and rows[13]["command"] is None
            assert rows[13]["ac"] == rows[12]["ac"] > 3000
            assert rows[20]["mode"] == "generator"
            assert all(r["observed"] == 0 for r in rows[20:27])
            assert rows[55]["evidence"] == "stale-phase" and rows[55]["command"] == 0
            assert rows[56]["observed"] == 0
            assert all(r["command"] is None and r["limit"] is None for r in rows[57:])
            assert rows[58]["state"] == "identity-mismatch"
            assert sum(r["command"] is not None for r in rows) == rows[-1]["accepted"]
            result.update(
                transport="loopback",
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
        assert all(
            not r["accepted"] for r in site.requests if 12 <= r["tick"] < 30
        ), result
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=(1, 2), default=1)
    parser.add_argument("--modbus", action="store_true")
    args = parser.parse_args()
    print(json.dumps(check(args.mode, args.modbus), allow_nan=False))
