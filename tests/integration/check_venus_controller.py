"""Run Victron's stock hub4control against a simulated three-phase solar site."""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "tools")]

from ess_feedback import ADAPTIVE_MODES, HOLDS  # noqa: E402
from ess_response import identify  # noqa: E402
from ess_site import PROFILES, events, point  # noqa: E402
from quattro_balance import summarize  # noqa: E402
from simulate_dbus_power_limit import DIAG, LIMIT, RATING, power_limit_lab  # noqa: E402
from venus_site import (  # noqa: E402
    HUB,
    LOADS,
    PHASES,
    PV,
    SETPOINT,
    Site,
    VerifiedSite,
    expected,
    measurements,
    balance,
)

__all__ = [
    "BUILD",
    "HUB",
    "LOADS",
    "PHASES",
    "PV",
    "SETPOINT",
    "Site",
    "VerifiedSite",
    "balance",
    "check",
    "controller",
    "expected",
    "measurements",
]

BUILD = "v3.90-beta22"
CONTROLLER = "2e246f1865b92ce86a38446621a5a88d982ccd32282bf44a5bf9f1c1545d1fb2"


@contextmanager
def controller(address):
    # Launch only the pinned Victron package inside the isolated test container.
    root = Path("/venus")
    binary = root / "opt/victronenergy/hub4control/hub4control"
    if not address.startswith("unix:") or not Path("/.dockerenv").exists():
        raise RuntimeError("Run in the private Venus container")
    # Docker Desktop also lists dormant kernel tunnel devices.
    if any(
        int(flags.read_text(), 16) & 1
        for flags in Path("/sys/class/net").glob("*/flags")
        if flags.parent.name != "lo"
    ):
        raise RuntimeError("Use --network none")
    if (root / "opt/victronenergy/version").read_text().splitlines()[0] != BUILD:
        raise RuntimeError("Unexpected Venus build")
    if hashlib.sha256(binary.read_bytes()).hexdigest() != CONTROLLER:
        raise RuntimeError("Unexpected hub4control executable")
    cmd = [
        root / "lib/ld-linux-aarch64.so.1",
        "--library-path",
        "/venus/lib:/venus/usr/lib",
        binary,
        "-b",
        address,
    ]
    env = dict(
        LANG="C.UTF-8",
        DBUS_SYSTEM_BUS_ADDRESS=address,
        DBUS_SESSION_BUS_ADDRESS=address,
    )
    with subprocess.Popen(
        cmd, env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr
    ) as proc:
        try:
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def check(
    mode,
    position,
    monitor=False,
    zero=False,
    gradient=0.5,
    seconds=13,
    quattro=False,
    trace=False,
    rise_hold=30,
    scenario=None,
    start_soc=None,
    priority="mppt",
    response_delay=0,
):
    from ve_utils import unwrap_dbus_value

    if rise_hold in ADAPTIVE_MODES and (not quattro or monitor):
        raise ValueError("Adaptive mode needs active --quattro feedback")
    if scenario and (not quattro or monitor or zero or rise_hold not in ADAPTIVE_MODES):
        raise ValueError(
            "Dynamic scenarios require --quattro and adaptive or placement"
        )
    if not scenario and (start_soc is not None or priority != "mppt"):
        raise ValueError("Use --scenario for dynamic battery settings")
    soc = start_soc if start_soc is not None else (85 if scenario else 100)
    site = Site(
        mode,
        position,
        (0, 0, 0) if zero else LOADS,
        quattro,
        scenario=scenario,
        soc=soc,
        priority=priority,
    )
    target = None if scenario else expected(mode, position, site.loads)
    initial = site.initial.available
    with power_limit_lab(
        site=site,
        available=initial,
        response_delay=response_delay,
        position=position,
        expose_limit=not monitor,
        retained_limit=True,
        gradient=gradient,
        rise_hold=rise_hold,
    ) as (item, step):
        step()

        def read(path):
            return unwrap_dbus_value(item(path).GetValue(timeout=2))

        assert read("/Position") == position
        assert read("/Ac/Power") == initial
        assert (LIMIT.lstrip("/") in read("/")) == (not monitor)
        samples = []
        with controller(site.address) as proc:
            start = time.monotonic()
            for tick in range(1, seconds + 1):
                time.sleep(max(0, start + tick - time.monotonic()))
                assert proc.poll() is None, "controller exited"
                step(available=point(scenario, tick).available if scenario else None)
                if scenario and any(t == tick for t, _, _ in PROFILES[scenario]):
                    site.verify_feedback()
                if not monitor:
                    samples.append(
                        (read(LIMIT), read("/Ac/Power"), read(DIAG + "RequestWatts"))
                    )
            status = site.status()
            if site.bank:
                site.verify_feedback()
            # Victron publishes the service and issues requests on separate
            # connections. Check the actual process on the private bus.
            senders = {sender for sender, _ in site.calls}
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
                assert pid == proc.pid, (name, pid, proc.pid)
        report = dict(
            build=BUILD,
            controller="1.4.6",
            rise_hold=rise_hold,
            mode=mode,
            position=position,
            loads=site.loads,
            gradient=gradient,
            seconds=seconds,
            monitor=monitor,
            shadow_w=target,
            status=status,
            requests=list(site.requests),
            calls_w=[value for sender, value in site.calls],
        )
        final_power = read("/Ac/Power")
        frame = site.frames[-1]
        assert len(site.frames) == seconds + 1
        report["flows"] = summarize(site.frames[1:])
        if trace or scenario:
            rows = [
                dict(
                    t=t,
                    **(site.responses[t] if site.bank else {}),
                    pv_w=initial if monitor or not t else samples[t - 1][1],
                    grid_w=[round(w, 2) for w in f.grid],
                    converter_w=[round(w, 2) for w in f.converter],
                    battery_w=round(f.battery, 2),
                    loss_w=round(f.loss, 2),
                )
                for t, f in enumerate(site.frames)
            ]
            if trace:
                report["trace"] = rows
            if scenario:
                report.update(
                    scenario=scenario,
                    start_soc=soc,
                    priority=priority,
                    events=events(scenario, rows),
                    identification=identify(rows, RATING),
                    response_delay=response_delay,
                    mppt_unused_wh=round(
                        sum(r["mppt_available_w"] - r["mppt_w"] for r in rows[1:])
                        / 3600,
                        4,
                    ),
                )
                assert all(r["pv_w"] <= r["available_w"] for r in rows)
                for row in rows:
                    assert 20 - 1e-8 <= row["soc"] <= 100 + 1e-8
                    if not row["bms_connected"]:
                        assert not row["phase_control"] and row["battery_w"] == 0
                        assert row.get("action") != "raise" and row["mppt_w"] == 0
        if site.bank:
            report["response"] = dict(
                overlapping_requests=sum(r["overlap"] for r in site.requests),
                discharge_while_limited_wh=round(
                    sum(r.get("discharge_w", 0) for r in site.responses) / 3600, 4
                ),
                commands=sum(r["command_w"] is not None for r in site.responses),
            )
            if rise_hold in ADAPTIVE_MODES:
                for row, flow in zip(site.responses, site.frames):
                    if rise_hold == "placement":
                        assert row.get("response") != "invalid-placement", row
                    cmd, limit = row["command_w"], row["readback_w"]
                    if cmd is None or cmd <= limit:
                        continue
                    assert (
                        row["action"] == "raise" and row["response"] == "settled"
                    ), row
                    assert cmd <= row["request_w"] and cmd <= RATING, row
                    assert cmd - limit <= RATING * 0.02, row
                    margin = sum(flow.grid) if mode == 1 else 3 * min(flow.grid)
                    assert cmd - limit <= margin - SETPOINT + 1e-6, row
                    if rise_hold == "placement":
                        assert cmd - limit <= row["placement_room_w"], row
                report["response"]["raises"] = [
                    [t, r["hold_s"], r["command_w"]]
                    for t, r in enumerate(site.responses)
                    if r.get("action") == "raise" and r["command_w"] is not None
                ]
            bank = site.bank
            assert site.phase_senders and bank.active_ticks and len(bank.commands) >= 2
            assert (
                abs(
                    (bank.initial_ws - bank.energy_ws) / 3600
                    + report["flows"]["battery_charge_wh"]
                    - report["flows"]["battery_discharge_wh"]
                )
                < 0.00011
            )
            if mode == 1:
                assert all(len(set(f.converter)) == 1 for f in site.frames)
            elif (
                not scenario
                and not monitor
                and not zero
                and position == 1
                and seconds >= 48
            ):
                assert report["flows"]["dc_transfer_wh"] > 0
            report["quattro"] = dict(
                counts=list(bank.counts.values()),
                commands=bank.commands,
                active_s=bank.active_ticks,
                soc=bank.soc,
                converter_w=[round(w, 2) for w in frame.converter],
                battery_w=round(frame.battery, 2),
                loss_w=round(frame.loss, 2),
            )
        report.update(
            final_power_w=final_power,
            final_net_import_w=round(sum(frame.grid), 2),
            final_phase_import_w=[round(w, 2) for w in frame.grid],
        )
        assert (
            status["Ess/EnergyMeterInUse"] == 1 and status["Alarms/NoGridMeter"] == 0
        ), report
        if monitor:
            assert (
                not site.calls and not site.requests and read("/Ac/Power") == PV
            ), report
            assert LIMIT.lstrip("/") not in read("/"), report
            return report
        assert report["calls_w"] == [r["watts"] for r in site.requests], report
        assert len(site.requests) >= 2 and all(
            r["accepted"] for r in site.requests
        ), report
        assert status["PvPowerLimiterActive"] == 1, report
        if not scenario:
            assert site.requests[0]["watts"] == target, report
        # Flush a call that landed just before the controller stopped.
        for _ in range(2):
            step()
            samples.append(
                (read(LIMIT), read("/Ac/Power"), read(DIAG + "RequestWatts"))
            )
        first = site.requests[0]["tick"]
        if not scenario:
            assert samples[first] == (RATING, PV, target), (samples, report)
            assert samples[first + 1][0] == target, (samples, report)
            assert samples[first + 1][1] > target
        for request in site.requests:
            index = request["tick"]
            assert (
                request["value_type"] == "Double"
                and samples[index][2] == request["watts"]
            )
            observed = samples[index + 1][0]
            assert observed <= int(request["watts"]), (observed, report)
            if request["watts"] < samples[index][0]:
                assert observed == int(request["watts"]), (observed, report)
            request["readback_w"] = observed
            request["power_w"] = samples[index][1]
            if target is not None:
                request["delta_from_initial_shadow_w"] = round(
                    request["watts"] - target, 3
                )
        # Only the virtual model advances after the real controller exits.
        for _ in range(62):
            step()
        deadline = read(DIAG + "DeadlineSecond")
        confirmed = read(DIAG + "ConfirmedSecond")
        assert (
            read(LIMIT) == RATING and read(DIAG + "FallbackState") == "on-time"
        ), report
        assert deadline == site.requests[-1]["tick"] + 1 + 60
        report.update(
            readback_w=samples[first + 1][0],
            power_at_readback_w=samples[first + 1][1],
            fallback_s=confirmed - (deadline - 60),
            fallback_w=read(LIMIT),
        )
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", type=int, choices=(1, 2), default=1)
    parser.add_argument("--position", type=int, choices=(1, 2), default=1)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    parser.add_argument("--seconds", type=int, choices=(13, 48, 78, 158), default=13)
    parser.add_argument("--monitor", action="store_true")
    parser.add_argument(
        "--quattro",
        action="store_true",
        help="Apply VE.Bus phase setpoints on a shared DC bus",
    )
    parser.add_argument(
        "--trace", action="store_true", help="Include one-second power flows in JSON"
    )
    parser.add_argument(
        "--rise-hold", choices=(*map(str, HOLDS), *ADAPTIVE_MODES), default="30"
    )
    parser.add_argument("--zero", action="store_true")
    # Source transfers need the guarded service in check_dynamic_return.py.
    parser.add_argument("--scenario", choices=("house", "bms"))
    parser.add_argument("--start-soc", type=float)
    parser.add_argument("--priority", choices=("mppt", "ac"), default="mppt")
    parser.add_argument("--response-delay", type=int, default=0)
    args = parser.parse_args()
    if args.rise_hold not in ADAPTIVE_MODES:
        args.rise_hold = int(args.rise_hold)
    print(json.dumps(check(**vars(args)), allow_nan=False))
