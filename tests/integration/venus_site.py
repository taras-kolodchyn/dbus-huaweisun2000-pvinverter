"""Private Quattro site, electrical measurements and controller sender checks."""

from contextlib import ExitStack

from ess_feedback import Feedback, VEBus
from ess_site import Point, point
from private_dbus import unexport_service
from quattro_balance import DC_V, DISCHARGE_A, PHASES, QuattroBank, balance
from simulate_dbus_power_limit import BUS_ITEM, DIAG, LIMIT, RATING
from simulate_victron_shadow import gx_sample
from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow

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
        self.exports = ExitStack()
        self.buses = []
        self.requests = []
        self.calls = []

    def service(self, name, data):
        import dbus
        from vedbus import VeDbusService

        bus = dbus.bus.BusConnection(self.address)
        self.buses.append(bus)
        self.exports.callback(bus.close)
        s = VeDbusService("com.victronenergy." + name, bus=bus, register=False)
        self.exports.callback(unexport_service, s)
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
        self.exports.close()
        self.buses.clear()

    def _watch(self, bus, callback):
        bus.add_message_filter(callback)
        self.exports.callback(bus.remove_message_filter, callback)

    def register(self, address, client, server):
        self.address, self.client = address, client
        soc = self.bank.soc if self.bank else 100
        self._watch(server, self.observe)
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
            self._watch(self.buses[-1], self.observe_phase)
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
