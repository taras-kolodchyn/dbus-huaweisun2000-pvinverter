"""Run Victron's stock hub4control against a simulated three-phase solar site."""

import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from ess_feedback import ADAPTIVE_MODES, Feedback, HOLDS, VEBus  # noqa: E402
from ess_response import identify  # noqa: E402
from ess_site import Point, PROFILES, events, point  # noqa: E402
from quattro_balance import (  # noqa: E402
    DC_V,
    DISCHARGE_A,
    PHASES,
    QuattroBank,
    balance,
    summarize,
)
from simulate_dbus_power_limit import (  # noqa: E402
    BUS_ITEM,
    DIAG,
    LIMIT,
    RATING,
    power_limit_lab,
)
from simulate_victron_shadow import gx_sample  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow  # noqa: E402

BUILD = "v3.90-beta22"
CONTROLLER = "2e246f1865b92ce86a38446621a5a88d982ccd32282bf44a5bf9f1c1545d1fb2"
HUB = "com.victronenergy.hub4"
LOADS = (2000, 3000, 4000)
PV = 12000
SETPOINT = 50


def expected(mode, position, loads):
    """Independently ask the driver's real Shadow Mode for its first target."""
    model = VictronShadow()
    pv = {"/Ac/Power": PV, "/Ac/MaxPower": RATING}
    flows = [w - PV / 3 for w in loads]
    pair = dict(State="active", Generation=PV, GridPower=sum(flows))
    gx = gx_sample(
        Hub4Mode=mode,
        Soc=100,
        BatteryPower=0,
        ChargeCurrentLimit=0,
        GridSetpoint=SETPOINT,
    )
    for i, flow in enumerate(flows, 1):
        pair[f"L{i}/GridPower"] = flow
        gx[f"L{i}/InputPower"] = flow if position == 1 else loads[i - 1]
        gx[f"L{i}/OutputPower"] = flow if position == 1 else loads[i - 1]
    gx["Mppt1/Current"] = gx["Mppt2/Current"] = 0
    for t in (100, 105):
        model.observe(t, pv, None, pair)
        row = model.evaluate(t, (t, gx), position)
    return row["Target"]


def measurements(flow):
    """Separate the grid meter from VE.Bus input when PV is upstream."""
    grid = {"/Ac/Power": sum(flow.grid), "/Ac/NumberOfPhases": 3}
    ve = {"/Ac/ActiveIn/P": sum(flow.active_in), "/Ac/Out/P": sum(flow.output)}
    for i, (meter, active, output) in enumerate(
        zip(flow.grid, flow.active_in, flow.output), 1
    ):
        grid[f"/Ac/L{i}/Power"] = meter
        grid[f"/Ac/L{i}/Voltage"] = 230.0
        grid[f"/Ac/L{i}/Current"] = meter / 230
        ve[f"/Ac/ActiveIn/L{i}/P"] = active
        ve[f"/Ac/ActiveIn/L{i}/I"] = active / 230
        ve[f"/Ac/Out/L{i}/P"] = output
    return grid, ve


class Site:
    setpoint = SETPOINT
    soc_floor = 20

    def profile_at(self, second):
        return point(self.scenario, second)

    def __init__(
        self,
        mode,
        position,
        loads,
        quattro=False,
        *,
        scenario=None,
        soc=100,
        priority="mppt",
    ):
        self.scenario = scenario
        self.initial = point(scenario, 0) if scenario else Point(loads)
        self.input = self.initial
        self.active_input = 1
        self.bank = QuattroBank(soc, priority) if quattro else None
        self.phase_senders = set()
        self.next_tick = 0
        self.frames = []
        self.responses = []
        self.mode, self.position, self.loads = mode, position, loads
        self.services = []
        self.buses = []
        self.requests = []
        self.calls = []

    def service(self, name, data):
        import dbus
        from vedbus import VeDbusService

        bus = dbus.bus.BusConnection(self.address)
        self.buses.append(bus)
        s = VeDbusService("com.victronenergy." + name, bus=bus, register=False)
        self.services.append(s)
        data.update(
            {
                "/DeviceInstance": 0,
                "/Connected": 1,
                "/ProductName": "simulation",
                "/ProductId": 123,
            }
        )
        for path, value in data.items():
            s.add_path(path, value, writeable=True)
        s.register()
        return s

    def close(self):
        for bus in self.buses:
            bus.close()

    def register(self, address, client, server):
        self.address, self.client = address, client
        soc = self.bank.soc if self.bank else 100
        server.add_message_filter(self.observe)
        settings = dict(
            AcPowerSetPoint=self.setpoint,
            MaxChargePercentage=100,
            MaxDischargePercentage=100,
            MaxChargePower=-1,
            MaxDischargePower=-1,
            PreventFeedback=1,
            RunWithoutGridMeter=0,
            GridMeterRequired=1,
            OvervoltageFeedIn=0,
            Hub4Mode=self.mode,
            AlwaysPeakShave=0,
            BatteryUse=1,
            PvPowerSetpointOffset=0,
            AcInputLimit=-1,
            AcExportLimit=0,
        )
        settings.update(
            {"BatteryLife/State": 2, "BatteryLife/MinimumSocLimit": self.soc_floor}
        )
        self.service(
            "settings", {"/Settings/CGwacs/" + k: v for k, v in settings.items()}
        )
        self.system = self.service(
            "system",
            {
                "/VebusService": "com.victronenergy.vebus.lab",
                "/Ac/ActiveIn/Source": 1,
                "/ActiveBatteryService": "com.victronenergy.battery.lab",
                "/Dc/Battery/Soc": soc,
                "/Dc/Battery/Power": 0,
                "/Dc/Pv/Power": 0,
                "/Dc/Pv/Current": 0,
                "/Control/Dvcc": 1,
                "/Control/ActiveSocLimit": self.soc_floor,
            },
        )
        self.battery = self.service(
            "battery.lab",
            {
                "/Soc": soc,
                "/Dc/0/Voltage": DC_V,
                "/Dc/0/Current": 0.0,
                "/Dc/0/Power": 0.0,
                "/Info/MaxChargeCurrent": float(self.input.ccl),
                "/Info/MaxDischargeCurrent": DISCHARGE_A,
                "/Info/MaxChargeVoltage": 52.0,
            },
        )
        ve = {
            "/Hub4/AssistantId": 5,
            "/Hub4/DisableFeedIn": 1,
            "/Hub4/Sustain": 0,
            "/Hub4/DoNotFeedInOvervoltage": 1,
            "/Hub4/TargetPowerIsMaxFeedIn": 0,
            "/Hub4/FixSolarOffsetTo100mV": 0,
            "/Hub4/DoNotLimitDifferenceBetweenPowerSetPointAndActual": 0,
            "/Hub4/DoNotLimitPowerSetPointIncrease": 0,
            "/FirmwareVersion": 0x509,
            "/State": 9,
            "/Ac/ActiveIn/ActiveInput": self.active_input,
            "/Ac/NumberOfPhases": 3,
            "/Interfaces/Mk2/Status/Baudrate": 115200,
            "/Ac/Out/NominalInverterPower": 24000,
            "/Dc/0/Voltage": DC_V,
            "/Dc/0/Current": 0.0,
            "/Dc/0/Power": 0.0,
            "/Dc/0/MaxChargeCurrent": self.input.ccl,
            "/Soc": soc,
            "/Mode": 3,
        }
        grid, ac = measurements(
            balance(self.mode, self.position, self.loads, self.initial.available)
        )
        ve.update(ac)
        for i in range(1, 4):
            for key in ("AcPowerSetpoint", "MaxFeedInPower", "OverruledShoreLimit"):
                ve[f"/Hub4/L{i}/{key}"] = 0
        self.ve = self.service("vebus.lab", ve)
        if self.bank:
            self.buses[-1].add_message_filter(self.observe_phase)
        self.grid = self.service("grid.lab", grid)

    def sample(self, second, power, available):
        # A failed Modbus poll can leave a gap in the recorded frames.
        self.next_tick = second + 1
        if self.scenario:
            self.input = self.profile_at(second)
        x = self.input
        args = self.mode, self.position, x.loads, power
        flow = (
            self.bank.step(
                second, *args, ccl=x.ccl, dcl=x.dcl, mppt=x.mppt, connected=x.connected
            )
            if self.bank
            else balance(*args)
        )
        self.frames.append(flow)
        if not self.bank:
            return None
        return Feedback(
            second,
            self.position,
            self.mode,
            power,
            available,
            flow.grid,
            flow.battery,
            self.setpoint,
            True,
            self.bank.active,
            (
                VEBus(
                    second,
                    self.active_input,
                    flow.active_in,
                    flow.output,
                    self.bank.commands[-1][1],
                    self.bank.discharge_limit,
                    self.bank.charge_limit,
                    x.mppt,
                    self.bank.priority,
                )
                if self.bank.active
                else None
            ),
        )

    def publish_flows(self):
        flow = self.frames[-1]
        grid, ve = measurements(flow)
        updates = [(self.grid, grid), (self.ve, ve)]
        if self.bank:
            battery = {
                "/Soc": self.bank.soc,
                "/Dc/0/Power": flow.battery,
                "/Dc/0/Current": flow.battery / DC_V,
            }
            ve.update(battery)
            if self.scenario:
                # The battery measures net DC. VE.Bus excludes DC solar.
                ve["/Dc/0/Power"] = flow.battery - flow.mppt
                ve["/Dc/0/Current"] = ve["/Dc/0/Power"] / DC_V
                ve["/Dc/0/MaxChargeCurrent"] = (
                    max(0, self.bank.charge_limit - flow.mppt) / DC_V
                )
                battery.update(
                    {
                        "/Connected": int(self.input.connected),
                        "/Info/MaxChargeCurrent": self.bank.charge_limit / DC_V,
                        "/Info/MaxDischargeCurrent": self.bank.discharge_limit / DC_V,
                    }
                )
            updates.extend(
                [
                    (self.battery, battery),
                    (
                        self.system,
                        {
                            "/Dc/Battery/Soc": self.bank.soc,
                            "/Dc/Battery/Power": flow.battery,
                            "/Dc/Pv/Power": flow.mppt,
                            "/Dc/Pv/Current": flow.mppt / DC_V,
                        },
                    ),
                ]
            )
        for service, items in updates:
            with service:
                for path, value in items.items():
                    service[path] = value

    def publish(self, model):
        self.publish_flows()
        if not self.bank:
            return
        flow = self.frames[-1]
        planner = model.supervisor.planner
        status = {}
        if planner and planner.limiter:
            status = planner.guard.status.copy()
            if not planner.adaptive:
                for key in ("hold_s", "action"):
                    status.pop(key, None)
        if self.scenario:
            status.update(
                loads_w=self.input.loads,
                result=model.paths[DIAG + "Result"],
                available_w=self.input.available,
                mppt_available_w=self.input.mppt,
                mppt_w=flow.mppt,
                charge_limit_w=self.bank.charge_limit,
                discharge_limit_w=self.bank.discharge_limit,
                soc=self.bank.soc,
                bms_connected=self.input.connected,
                phase_control=self.bank.active,
            )
        self.responses.append(
            dict(
                **status,
                state=model.paths[DIAG + "State"],
                target_w=model.paths[DIAG + "TargetWatts"],
                readback_w=model.paths[LIMIT],
                command_w=model.paths[DIAG + "CommandWatts"],
                request_w=model.paths[DIAG + "RequestWatts"],
            )
        )

    def observe_phase(self, connection, message):
        from dbus.lowlevel import HANDLER_RESULT_NOT_YET_HANDLED

        path = message.get_path()
        if path in PHASES and message.get_member() == "SetValue":
            self.phase_senders.add(message.get_sender())
            self.bank.receive(self.next_tick, path, float(message.get_args_list()[0]))
        return HANDLER_RESULT_NOT_YET_HANDLED

    def observe(self, connection, message):
        # Count incoming calls even when the simulated service omits the path.
        from dbus.lowlevel import HANDLER_RESULT_NOT_YET_HANDLED

        if message.get_path() == LIMIT and message.get_member() == "SetValue":
            self.calls.append((message.get_sender(), float(message.get_args_list()[0])))
        return HANDLER_RESULT_NOT_YET_HANDLED

    def request(self, second, value, accepted):
        # Capture the state at SetValue, before the next poll can finish a ramp.
        current = self.responses[-1] if self.responses else {}
        prior = current.get("target_w")
        self.requests.append(
            dict(
                tick=second,
                overlap=prior is not None
                and (
                    current["readback_w"] != prior
                    or current.get("response") in ("above-limit", "below-limit")
                ),
                watts=float(value),
                accepted=accepted,
                value_type=type(value).__name__,
            )
        )

    def read_service(self, name):
        import dbus
        from ve_utils import unwrap_dbus_value

        proxy = self.client.get_object(name, "/", introspect=False)
        data = dbus.Interface(proxy, BUS_ITEM).GetValue(timeout=2)
        return {k: unwrap_dbus_value(v) for k, v in data.items()}

    def verify_feedback(self):
        """Read back the same measurements available to the stock process."""
        frame = self.frames[-1]
        grid, ve = measurements(frame)
        ve["/Soc"] = self.bank.soc
        battery = {"/Dc/0/Power": frame.battery, "/Soc": self.bank.soc}
        if self.scenario:
            battery.update(
                {
                    "/Connected": int(self.input.connected),
                    "/Info/MaxChargeCurrent": self.bank.charge_limit / DC_V,
                    "/Info/MaxDischargeCurrent": self.bank.discharge_limit / DC_V,
                }
            )
            ve["/Dc/0/Power"] = frame.battery - frame.mppt
        for service, expected in (
            ("grid.lab", grid),
            ("vebus.lab", ve),
            ("battery.lab", battery),
            (
                "system",
                {
                    "/Dc/Battery/Power": frame.battery,
                    "/Dc/Battery/Soc": self.bank.soc,
                    "/Dc/Pv/Power": frame.mppt,
                },
            ),
        ):
            data = self.read_service("com.victronenergy." + service)
            for path, value in expected.items():
                assert data[path[1:]] == value, (service, path, value, data[path[1:]])

    def status(self):
        data = self.read_service(HUB)
        return {
            k: data[k]
            for k in (
                "PvPowerLimiterActive",
                "Ess/EnergyMeterInUse",
                "Alarms/NoGridMeter",
            )
        }


class VerifiedSite(Site):
    """Accept only senders from the pinned lab process."""

    process = None

    def controller_sender(self, owner, sender):
        import dbus

        if not self.process or self.process.poll() is not None:
            return False
        try:
            return all(
                self.client.call_blocking(
                    "org.freedesktop.DBus",
                    "/org/freedesktop/DBus",
                    "org.freedesktop.DBus",
                    "GetConnectionUnixProcessID",
                    "s",
                    (name,),
                    timeout=2,
                )
                == self.process.pid
                for name in (owner, sender)
            )
        except dbus.DBusException:
            return False

    def verify_sender(self):
        owner = self.client.get_name_owner(HUB)
        for name in {s for s, _ in self.calls} | self.phase_senders | {owner}:
            assert self.controller_sender(owner, name)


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
