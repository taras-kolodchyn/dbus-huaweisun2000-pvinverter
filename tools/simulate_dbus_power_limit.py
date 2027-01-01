"""Exercise Venus /Ac/PowerLimit on a disposable private bus with synthetic PV."""

import argparse
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
import csv
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

from simulate_venus_ess import (  # noqa: E402
    ESS_TIMEOUT,
    SimulatedInverter,
    Supervisor,
    add_control_options,
)
from simulate_smart_dongle import LAB_SERIAL, private_dongle  # noqa: E402
from ess_telemetry import AGREEMENT_W, Balance, Evidence, valid  # noqa: E402
from ess_ownership import Ownership  # noqa: E402
from ess_watchdog import Plan  # noqa: E402
from ess_source_recovery import SourceRecovery  # noqa: E402
from ess_feedback import Feedback, VEBus, ac_return_cap, placement_room  # noqa: E402

SERVICE = "com.victronenergy.pvinverter.simulation"
BUS_ITEM = "com.victronenergy.BusItem"
LIMIT = "/Ac/PowerLimit"
DIAG = "/Diagnostics/PowerLimit/"
RATING = 30000
PHASE_POWERS = ("/Ac/L1/Power", "/Ac/L2/Power", "/Ac/L3/Power")


@dataclass(frozen=True)
class Supply:
    """A single GX snapshot for the AC-Out lab with grid on input 2."""

    tick: int
    source: int
    active: int
    bms: bool
    island_w: int | None = None
    grid_w: int | None = None
    evidence: Evidence | None = None
    feedback: Feedback | None = None
    balance: Balance | None = None

    def feedback_issue(self, now):
        """On AC-Out the grid meter and VE.Bus see the same three inputs."""
        f = self.feedback
        if not isinstance(f, Feedback) or f.position != 1 or f.second != now:
            return None
        ve = f.ve
        if not isinstance(ve, VEBus) or ve.second != now or ve.active_input != 1:
            return None
        if (
            not isinstance(ve.active_in, tuple)
            or len(ve.active_in) != 3
            or any(not valid(w) for w in ve.active_in)
            or any(
                abs(a - b) > AGREEMENT_W
                for a, b in zip(ve.active_in, self.evidence.phases)
            )
        ):
            return "phase-disagreement"
        if (
            ve.charge_limit != self.evidence.charge_w
            or not valid(ve.mppt)
            or self.evidence.mppt_used > ve.mppt
            or self.evidence.mppt_reserve > ve.mppt
            or (
                f.phase_control is True
                and placement_room(f, 0, RATING, mppt_used=self.evidence.mppt_used)
                is None
            )
        ):
            return "dc-disagreement"
        return None

    def mode(self, now):
        if (
            any(type(v) is not int for v in (self.tick, self.source, self.active))
            or self.tick != now
            or self.bms is not True
        ):
            return "unknown"
        mode = {(1, 1): "grid", (240, 240): "island", (2, 0): "generator"}.get(
            (self.source, self.active), "unknown"
        )
        if mode == "grid" and (
            type(self.grid_w) is not int or not 0 <= self.grid_w <= RATING
        ):
            return "unknown"
        return mode


class PowerLimitModel:
    """A request received before tick N belongs to simulated second N."""

    SETTLED_TICKS = 5
    RECOVERY_SECONDS = 180

    def __init__(
        self,
        *,
        ceiling=RATING,
        available=12000,
        gradient=0.5,
        retained_limit=False,
        readback_delay=1,
        confirmation_seconds=3,
        device_ttl=10,
        release_margin=None,
        min_interval=3,
        rise_hold=30,
        response_delay=0,
        source_policy=False,
        dongle_guard=False,
        check_inputs=False,
        check_balance=False,
        forecast=False,
        adaptive=False,
        continuous_feedback=False,
        responsive=False,
        anticipate=False,
        guard_owner=False,
    ):
        if type(guard_owner) is not bool:
            raise ValueError("Expected a boolean ownership guard")
        self.ownership = (
            Ownership(ceiling, confirmation_seconds) if guard_owner else None
        )
        if type(check_balance) is not bool or (check_balance and not check_inputs):
            raise ValueError("Balance checks require checked source recovery")
        self.check_balance = check_balance
        if check_inputs and not dongle_guard:
            raise ValueError("Input checks require guarded source recovery")
        if type(forecast) is not bool or (forecast and not check_inputs):
            raise ValueError("Forecast requires checked source recovery")
        if type(adaptive) is not bool or (adaptive and not check_inputs):
            raise ValueError("Adaptive recovery requires checked source recovery")
        if type(continuous_feedback) is not bool or (
            continuous_feedback and not check_inputs
        ):
            raise ValueError(
                "Continuous meter feedback requires checked source recovery"
            )
        if type(responsive) is not bool or (responsive and not adaptive):
            raise ValueError("Responsive reserve requires adaptive recovery")
        if type(anticipate) is not bool or (anticipate and not responsive):
            raise ValueError("Load drop prediction requires responsive reserve")
        self.continuous_feedback = continuous_feedback
        self.adaptive = None
        if adaptive:
            from ess_adaptive import AdaptiveRecovery

            self.adaptive = AdaptiveRecovery(
                RATING, responsive, gradient, response_delay, anticipate
            )
        self.prediction = None
        self.forecast = None
        if forecast:
            from ess_forecast import PowerForecast

            self.forecast = PowerForecast(RATING, self.adaptive)
        self.check_inputs = check_inputs
        self.grid_recovery = False
        self.return_start = None
        self.settled_ticks = 0
        self.last_charge = None
        self.dongle_guard = dongle_guard
        if dongle_guard and not source_policy:
            raise ValueError("Dongle guard requires source recovery")
        if type(readback_delay) is not int or not 1 <= readback_delay <= 60:
            raise ValueError("Expected a readback delay of 1 to 60 seconds")
        self.source_policy = source_policy
        self.pending = self.supply = None
        if source_policy:
            if ceiling != RATING or not device_ttl:
                raise ValueError("Source lab requires the rated ceiling and a timer")
            if (confirmation_seconds, release_margin, min_interval, rise_hold) != (
                3,
                None,
                3,
                30,
            ):
                raise ValueError("Source mode uses its own fixed planner settings")
            self.supervisor = SourceRecovery(
                "synthetic-sun2000",
                ceiling,
                device_ttl,
                proposal_gap=6,
                dongle_guard=dongle_guard,
                forecast=self.forecast,
            )
        else:
            self.supervisor = Supervisor(
                "synthetic-sun2000",
                RATING,
                ceiling,
                confirmation_seconds,
                device_ttl,
                release_margin=release_margin,
                min_interval=min_interval,
                rise_hold=rise_hold,
            )
        self.options = dict(
            ceiling=ceiling,
            available=available,
            gradient=gradient,
            retained_limit=retained_limit,
            device_ttl=device_ttl,
            readback_delay=readback_delay,
        )
        self.inverter = SimulatedInverter(RATING, **self.options)
        if type(response_delay) is not int or not 0 <= response_delay <= 10:
            raise ValueError("Expected an AC delay from 0 to 10 seconds")
        self.inverter.response_delay = response_delay
        self._dongle = None
        self.second = -1
        self.pv = None
        self.paths = {
            LIMIT: None,
            DIAG + "State": "waiting",
            DIAG + "RequestWatts": None,
            DIAG + "TargetWatts": None,
            DIAG + "CommandWatts": None,
            DIAG + "ReadbackWatts": None,
            DIAG + "DeadlineSecond": None,
            DIAG + "ConfirmedSecond": None,
            DIAG + "FallbackState": "idle",
            DIAG + "CommandCount": 0,
            DIAG + "Transport": "memory",
            DIAG + "Result": "none",
        }
        if self.ownership:
            self.paths[DIAG + "Ownership"] = self.ownership.state
        if source_policy:
            self.paths[DIAG + "Supply"] = "unknown"
        if check_inputs:
            self.paths[DIAG + "Evidence"] = "waiting"
            self.paths[DIAG + "RecoveryCapWatts"] = None
            self.paths[DIAG + "Recovering"] = False
        if adaptive:
            self.paths[DIAG + "ReserveWatts"] = None
            self.paths[DIAG + "ForecastReason"] = "waiting"
        if forecast:
            self.paths[DIAG + "ForecastStepWatts"] = None

    @contextmanager
    def loopback(self):
        """Attach only the paired test server, never a configured Modbus host."""
        if self.second != -1 or self._dongle is not None:
            raise RuntimeError("Choose a transport before the first sample")
        with private_dongle(
            **self.options, response_delay=self.inverter.response_delay
        ) as dongle:
            self._dongle = dongle
            self.paths[DIAG + "Transport"] = "loopback"
            try:
                yield dongle
            finally:
                self._dongle = None

    def request(self, watts, *, sender=None):
        if self.ownership and not self.ownership.authorize(sender):
            return False
        # The offline supervisor starts seeded with the assumed ceiling. Wait
        # for the first sample, and never queue work while recovery owns it.
        planner = self.supervisor.planner
        if self.source_policy:
            if (
                self.paths[LIMIT] is None
                or self.supply != "grid"
                or type(watts) not in (int, float)
                or not 0 <= watts <= RATING
            ):
                return False
            self.pending = watts if self.pending is None else min(self.pending, watts)
            return True
        return self.second >= 0 and planner is not None and planner.request(watts)

    def recovery_window(self, f, evidence, power, readback):
        """End the extra allowance on five settled samples or a hard timeout."""
        if self.supply != "grid":
            self.grid_recovery = True
            self.return_start = None
            self.settled_ticks = 0
        elif self.grid_recovery:
            if self.return_start is None:
                self.return_start = self.second
            settled = (
                self.supervisor.grid
                and self.supervisor.bound == readback == power
                and isinstance(f, Feedback)
                and f.valid(self.second, RATING)
                and f.position == 1
                and f.pv == power
                and f.battery >= 0
                and isinstance(f.ve, VEBus)
                and f.ve.active_input == 1
                and f.ve.charge_limit == evidence.charge_w
                and placement_room(f, 0, RATING, mppt_used=evidence.mppt_used) == 0
            )
            self.settled_ticks = self.settled_ticks + 1 if settled else 0
            if (
                self.settled_ticks >= self.SETTLED_TICKS
                or self.second - self.return_start >= self.RECOVERY_SECONDS
            ):
                self.grid_recovery = False
        self.paths[DIAG + "Recovering"] = self.grid_recovery

    def checked_feedback(self, f, evidence, power):
        return (
            isinstance(f, Feedback)
            and isinstance(f.ve, VEBus)
            and f.valid(self.second, RATING)
            and f.position == 1
            and f.ve.active_input == 1
            and f.ve.second == self.second
            and f.pv == power
            and f.grid == evidence.phases
        )

    def grid_demand(self, snapshot, request, power, readback):
        evidence, f = snapshot.evidence, snapshot.feedback
        sup = self.supervisor
        # Never allocate the same charging budget to AC and DC solar.
        free = evidence.charge_w - evidence.mppt_reserve
        cap = min(RATING, evidence.load_cap_w + int(free))
        if self.adaptive:
            if self.checked_feedback(f, evidence, power):
                cap = min(
                    cap, self.adaptive.observe(self.second, f, evidence, readback)
                )
            else:
                self.adaptive.reset()
        dropped = self.last_charge is not None and evidence.charge_w < self.last_charge
        # Enforce a tighter budget even between controller calls. After a
        # reconnect the first sample may only verify the recovery journal.
        if (dropped and evidence.charge_w == 0) or (
            sup.bound > cap
            and (
                dropped
                or (not sup.grid and evidence.charge_w == 0)
                or (isinstance(f, Feedback) and sup.bound < RATING)
            )
        ):
            self.supply = "charge-cut"
        self.recovery_window(f, evidence, power, readback)
        grid_cap = snapshot.grid_w
        feedback = None
        if (
            self.grid_recovery
            and self.supply == "grid"
            and isinstance(f, Feedback)
            and f.pv == power
            and f.grid == evidence.phases
        ):
            verified = ac_return_cap(
                f,
                self.second,
                grid_cap,
                RATING,
                mppt_used=evidence.mppt_used,
                charge=evidence.charge_w,
            )
            if verified is not None:
                grid_cap, feedback = verified, f
        cap = min(cap, grid_cap)
        self.paths[DIAG + "RecoveryCapWatts"] = cap
        if self.supply == "charge-cut" and request is None:
            request = cap
        return cap, request, feedback

    def source_step(self, snapshot, readback, power, identity_ok):
        sup = self.supervisor
        pending, self.pending = self.pending, None
        self.supply = (
            snapshot.mode(self.second)
            if isinstance(snapshot, Supply) and readback is not None
            else "unknown"
        )
        request = None
        feedback = None
        if self.supply == "grid" and pending is not None:
            request = min(int(pending), sup.ceiling)
            if not self.check_inputs:
                request = min(request, snapshot.grid_w)
        elif self.supply == "island":
            request = snapshot.island_w
        if self.check_inputs:
            self.paths[DIAG + "RecoveryCapWatts"] = None
            evidence = snapshot.evidence if isinstance(snapshot, Supply) else None
            if not identity_ok:
                issue = "identity-mismatch"
            elif readback is None:
                issue = "offline"
            elif self.supply == "unknown":
                issue = "invalid-source"
            elif not isinstance(evidence, Evidence):
                issue = "missing-evidence"
            else:
                issue = evidence.issue(
                    self.second, power, RATING, grid=self.supply == "grid"
                )
                if not issue and self.supply == "grid":
                    issue = snapshot.feedback_issue(self.second)
                if not issue and self.supply == "grid" and self.check_balance:
                    cross = snapshot.balance
                    if not isinstance(cross, Balance):
                        issue = "missing-balance"
                    elif (
                        isinstance(snapshot.feedback, Feedback)
                        and snapshot.feedback.position != cross.position
                    ):
                        issue = "position-disagreement"
                    else:
                        issue = cross.issue(self.second, power, evidence)
            self.paths[DIAG + "Evidence"] = issue or "valid"
            if issue:
                self.supply, request = "unknown", None
                self.recovery_window(None, None, power, readback)
            else:
                f = snapshot.feedback
                cap = min(RATING, evidence.load_cap_w + int(evidence.charge_w))
                if self.supply == "grid":
                    cap, request, feedback = self.grid_demand(
                        snapshot, request, power, readback
                    )
                else:
                    self.recovery_window(f, evidence, power, readback)
                if type(request) is int:
                    request = min(request, cap)
                self.last_charge = evidence.charge_w
        if self.adaptive:
            if self.supply not in ("grid", "charge-cut"):
                self.adaptive.reset()
            self.paths[DIAG + "ReserveWatts"] = self.adaptive.watts
        self.paths[DIAG + "Supply"] = self.supply
        self.paths[DIAG + "RequestWatts"] = pending
        if self.forecast:
            self.forecast.observe(self.second, feedback, readback)
        # A day-long grid run needs ordinary meter-based rises outside the
        # short recovery window. No extra discharge credit or forecast fit.
        if self.continuous_feedback and self.supply == "grid" and feedback is None:
            f = snapshot.feedback
            if self.checked_feedback(f, evidence, power):
                feedback = f
        if (
            feedback is not None
            and self.adaptive
            and self.adaptive.steady
            and not self.grid_recovery
        ):
            feedback = replace(feedback, steady_load=True)
        plan = sup.tick(
            self.second,
            request,
            readback,
            source=self.supply,
            power=power,
            identity_ok=identity_ok,
            feedback=feedback,
        )
        self.paths[DIAG + "FallbackState"] = "grid" if sup.grid else "protected"
        return plan

    def step(
        self,
        *,
        online=True,
        refuse=False,
        lost_ack=False,
        reboot=False,
        sample_site=None,
        available=None,
        supply=None,
        dongle_event=None,
    ):
        if available is not None:
            if type(available) not in (int, float) or not 0 <= available <= RATING:
                raise ValueError("Expected PV availability in watts")
            if self._dongle:
                self._dongle.inject("sun", available)
            self.inverter.available = available
            self.inverter.power = min(available, self.inverter.power)
        if self._dongle is None and self.paths[DIAG + "Transport"] == "loopback":
            raise RuntimeError("Loopback session ended")
        self.second += 1
        if dongle_event is not None:
            if self._dongle is None:
                raise ValueError("Fault injection requires loopback")
            self._dongle.inject(*dongle_event)
        if reboot:
            online = False
        identity_ok = True
        readback = power = None
        if self._dongle is None:
            observed = self.inverter.observe(self.second)
            readback = observed if online else None
            power = self.inverter.power
        elif online:
            try:
                power = self._dongle.read(32080)
                readback = self._dongle.read(40126)
                if self.dongle_guard and self._dongle.read(30015) != LAB_SERIAL:
                    identity_ok = online = False
                    power = readback = None
            except OSError:
                online = False
                power = readback = None
        feedback = None
        if sample_site is not None and online:
            feedback = sample_site(self.second, power, self.inverter.available)
        guard = self.ownership
        if guard:
            guard.observe(self.second, readback)
        if guard and guard.blocked:
            # Do not let timeout, renewal or a queued proposal overwrite a
            # foreign value. This session only observes until it is closed.
            self.pending = None
            self.paths[DIAG + "RequestWatts"] = None
            self.paths[DIAG + "FallbackState"] = "inhibited"
            plan = Plan(None, None, guard.state)
        elif self.source_policy:
            plan = self.source_step(
                feedback if sample_site is not None else supply,
                readback,
                power,
                identity_ok,
            )
        else:
            plan = self.supervisor.tick(
                self.second,
                None,
                readback,
                failure="reboot" if reboot else None,
                feedback=feedback,
                power=power,
            )
            self.paths[DIAG + "RequestWatts"] = self.supervisor.accepted
            self.paths[DIAG + "DeadlineSecond"] = self.supervisor.deadline
            self.paths[DIAG + "ConfirmedSecond"] = self.supervisor.confirmed_at
            self.paths[DIAG + "FallbackState"] = self.supervisor.fallback_state
        planner = self.supervisor.planner
        ready = planner is not None and planner.online and not planner.blocked
        self.paths[LIMIT] = (
            readback if ready and not (guard and guard.blocked) else None
        )
        self.paths[DIAG + "State"] = plan.state
        self.paths[DIAG + "TargetWatts"] = plan.target_watts
        self.paths[DIAG + "CommandWatts"] = plan.command_watts
        self.paths[DIAG + "ReadbackWatts"] = readback
        self.pv = None
        if online:
            self.pv = {
                "/Ac/Power": power,
                "/Ac/MaxPower": RATING,
                "/Ac/NumberOfPhases": 3,
                "/Diagnostics/DeviceStatus": 512,
                "/StatusCode": 7,
                **dict.fromkeys(PHASE_POWERS, power / 3),
            }
        result = "none" if online else "offline"
        command = plan.command_watts
        if command is not None:
            self.paths[DIAG + "CommandCount"] += 1
            result = "refused" if refuse else "lost-ack" if lost_ack else "ack"
            if self._dongle is not None:
                if refuse or lost_ack:
                    self._dongle.fail_next_write("refuse" if refuse else "lost-ack")
                try:
                    self._dongle.write(40126, command)
                except TimeoutError:
                    result = "lost-ack"
                except OSError:
                    result = "refused"
            if self.source_policy:
                blocked = self.supervisor.check_write(result, command, readback)
                if blocked:
                    self.paths[LIMIT] = None
                    self.paths[DIAG + "State"] = blocked.state
                    self.paths[DIAG + "FallbackState"] = "protected"
        if guard:
            if command is not None:
                guard.sent(self.second, command, result)
            self.paths[DIAG + "Ownership"] = guard.state
            if guard.blocked:
                self.paths[LIMIT] = None
                self.paths[DIAG + "State"] = guard.state
                self.paths[DIAG + "FallbackState"] = "inhibited"
        self.paths[DIAG + "Result"] = result
        if self.forecast:
            self.forecast.sent(command, result)
            prediction = self.forecast.decision
            self.prediction = (
                prediction
                if prediction and command == readback + prediction["step_w"]
                else None
            )
            self.paths[DIAG + "ForecastStepWatts"] = (
                self.prediction["step_w"] if self.prediction else None
            )
        if self.adaptive:
            self.adaptive.history.sent(command, result)
            reason = self.forecast.reason if self.forecast else "reserve-only"
            if self.supply not in ("grid", "charge-cut"):
                reason = "not-grid"
            elif result not in ("ack", "none"):
                reason = result
            elif command is not None and command < readback:
                reason = "tighten"
            elif self.prediction:
                reason = "forecast"
            elif plan.state == "grid-handoff":
                reason = "handoff"
            elif reason == "eligible":
                reason = (
                    "waiting-for-request"
                    if self.paths[DIAG + "RequestWatts"] is None
                    else "planner-hold"
                )
            self.paths[DIAG + "ForecastReason"] = reason
        if self._dongle is None:
            self.inverter.advance(self.second, None if refuse else command)
        else:
            self._dongle.advance()


@contextmanager
def private_bus():
    """Start our own daemon. Never take an address from the caller or environment."""
    from dbus.mainloop.glib import DBusGMainLoop

    DBusGMainLoop(set_as_default=True)
    with subprocess.Popen(
        ["dbus-daemon", "--session", "--nofork", "--print-address=1"],
        stdout=subprocess.PIPE,
        text=True,
    ) as daemon:
        try:
            address = daemon.stdout.readline().strip()
            if not address.startswith("unix:"):
                raise RuntimeError("Expected a private Unix D-Bus address")
            yield address
        finally:
            daemon.terminate()


@contextmanager
def power_limit_lab(
    *, modbus=False, position=1, expose_limit=True, site=None, timing=None, **options
):
    """Run the driver's PV service and an independent client on a private bus."""
    import dbus
    from gi.repository import GLib
    from ve_utils import unwrap_dbus_value
    from vedbus import VeDbusItemExport, VeDbusService
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths

    if options.get("source_policy") and (position != 1 or not expose_limit):
        raise ValueError("Source recovery lab requires the AC-Out limit path")
    if timing is None:
        model = PowerLimitModel(**options)
    else:
        from ess_timed_site import TimedModel

        if modbus or options or not expose_limit or site is None:
            raise ValueError("Timed ESS uses its own private transport and site")
        model = TimedModel(timing)

    hub = "com.victronenergy.hub4"
    writer = None

    def check_owner():
        if model.ownership:
            try:
                owner = server.get_name_owner(hub)
            except dbus.DBusException:
                owner = None
            model.ownership.update(owner)
            if writer and not server.name_has_owner(writer):
                model.ownership.stop("writer-lost")
            if (
                not model.ownership.blocked
                and hasattr(site, "controller_sender")
                and not site.controller_sender(owner, writer or owner)
            ):
                model.ownership.stop("unverified-controller")

    class LimitItem(VeDbusItemExport):
        # The standard setter skips equal writes and echoes new ones immediately.
        @dbus.service.method(
            BUS_ITEM, in_signature="v", out_signature="i", sender_keyword="sender"
        )
        def SetValue(self, value, sender=None):
            nonlocal writer
            check_owner()
            guard = model.ownership
            if guard and not guard.blocked:
                # The pinned Qt controller publishes hub4 and writes limits on
                # separate connections. Only its test fixture can attest both.
                if hasattr(site, "controller_sender"):
                    if not site.controller_sender(guard.owner, sender):
                        guard.stop("foreign-sender")
                    elif writer is not None and sender != writer:
                        guard.stop("writer-replaced")
                    else:
                        writer = sender
                        sender = guard.owner
            accepted = model.request(unwrap_dbus_value(value), sender=sender)
            if site is not None:
                site.request(model.second, value, accepted)
            return 0 if accepted else 2

    class SimulationService(VeDbusService):
        def add_path(self, path, value, **kwargs):
            kwargs["writeable"] = path == LIMIT
            if path == LIMIT:
                kwargs["itemtype"] = LimitItem
                kwargs["gettextcallback"] = lambda _, w: (
                    "---" if w is None else f"{w} W"
                )
            elif path == "/Mgmt/Connection":
                value = "Simulation only"
            elif path == "/Connected":
                value = 0
            elif path == "/Ac/MaxPower":
                value = RATING
            elif path == "/Ac/Power" or path in PHASE_POWERS:
                value = None
            return super().add_path(path, value, **kwargs)

    def factory(name, *, register):
        service = SimulationService(name, bus=server, register=register)
        if expose_limit:
            for path, value in model.paths.items():
                service.add_path(path, value)
        return service

    def item(path):
        return dbus.Interface(client.get_object(SERVICE, path), BUS_ITEM)

    def step(**kwargs):
        # Serialize each virtual tick with SetValue on the GLib thread.
        done = Future()

        def poll():
            try:
                check_owner()
                model.step(
                    sample_site=site.sample if site is not None else None, **kwargs
                )
                if timing is None or model.new_sample:
                    driver._update()
                with driver._dbusservice as service:
                    if expose_limit:
                        for path, value in model.paths.items():
                            service[path] = value
                    if model.pv is None:
                        for path in ("/Ac/Power", *PHASE_POWERS):
                            service[path] = None
                if site is not None and (timing is not None or model.pv is not None):
                    site.publish(model)
                done.set_result(model._dongle.snapshot() if modbus else None)
            except Exception as exc:
                done.set_exception(exc)
            return False

        GLib.idle_add(poll)
        return done.result(timeout=5)

    settings = dict(
        smart_meter=0,
        shadow_mode=0,
        position=position,
        update_time_ms=1000,
        custom_name="SUN2000 simulation",
    )
    with private_bus() as address, model.loopback() if modbus else nullcontext():
        server = dbus.bus.BusConnection(address)
        client = dbus.bus.BusConnection(address)
        if model.ownership:

            def changed(name, old, new):
                if name == hub:
                    model.ownership.update(new or None)
                elif name == writer and name != model.ownership.owner and not new:
                    model.ownership.stop("writer-lost")

            server.add_signal_receiver(
                changed,
                signal_name="NameOwnerChanged",
                dbus_interface="org.freedesktop.DBus",
                bus_name="org.freedesktop.DBus",
            )
        loop = GLib.MainLoop()
        worker = threading.Thread(target=loop.run, daemon=True)
        try:
            driver = DbusSun2000Service(
                SERVICE,
                SimpleNamespace(get=settings.get, get_vrm_instance=lambda: 1),
                _build_dbus_paths(),
                SimpleNamespace(getData=lambda: model.pv),
                service_factory=factory,
                timeout_add=lambda *_: None,
            )
            if site is not None:
                site.register(address, client, server)
            worker.start()
            yield item, step
        finally:
            loop.quit()
            if worker.is_alive():
                worker.join(timeout=2)
            if site is not None:
                site.close()
            client.close()
            server.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ceiling-watts", type=int, default=RATING)
    parser.add_argument("--available-watts", type=int, default=12000)
    parser.add_argument("--gradient", type=float, choices=(0.5, 5), default=0.5)
    add_control_options(parser)
    parser.add_argument("--readback-delay", type=int, choices=range(1, 6), default=1)
    parser.add_argument(
        "--modbus",
        action="store_true",
        help="Use only the built-in loopback Modbus TCP emulator",
    )
    parser.add_argument(
        "--fault",
        choices=("refuse", "lost-ack", "disconnect", "reboot"),
        help="Inject a fault on one simulated second",
    )
    parser.add_argument("--fault-second", type=int, help="Default: first request")
    parser.add_argument(
        "--request",
        type=int,
        action="append",
        nargs=2,
        metavar=("SECOND", "WATTS"),
        help="Repeat for each ESS call, starting at second 1",
    )
    args = parser.parse_args()
    calls = dict(args.request or [(1, 9000), (6, 9000)])
    if args.request and len(calls) != len(args.request):
        parser.error("Specify at most one request per second")
    if any(t < 1 or not 0 <= w <= RATING for t, w in calls.items()):
        parser.error("Expected positive seconds and 0–30000 watts")
    if not all(0 <= w <= RATING for w in (args.ceiling_watts, args.available_watts)):
        parser.error("Ceiling and available power must be within 0–30000 watts")
    fault_second = min(calls) if args.fault_second is None else args.fault_second
    if args.fault_second is not None and (
        not args.fault or not 1 <= fault_second <= max(calls) + ESS_TIMEOUT
    ):
        parser.error("Use --fault-second with a fault within the simulation")

    from ve_utils import unwrap_dbus_value

    with power_limit_lab(
        ceiling=args.ceiling_watts,
        available=args.available_watts,
        gradient=args.gradient,
        retained_limit=args.retained_limit,
        confirmation_seconds=args.confirmation_seconds,
        device_ttl=args.device_ttl,
        readback_delay=args.readback_delay,
        release_margin=args.release_margin,
        min_interval=args.min_interval,
        modbus=args.modbus,
    ) as (item, step):
        limit = item(LIMIT)
        fields = {
            "request_watts": item(DIAG + "RequestWatts"),
            "target_watts": item(DIAG + "TargetWatts"),
            "command_watts": item(DIAG + "CommandWatts"),
            "limit_watts": limit,
            "power_watts": item("/Ac/Power"),
            "state": item(DIAG + "State"),
            "transport": item(DIAG + "Transport"),
            "result": item(DIAG + "Result"),
            "command_count": item(DIAG + "CommandCount"),
            "deadline_second": item(DIAG + "DeadlineSecond"),
            "confirmed_second": item(DIAG + "ConfirmedSecond"),
            "fallback_state": item(DIAG + "FallbackState"),
        }
        writer = csv.writer(sys.stdout)
        writer.writerow(["second", *fields, "set_value_result"])
        for second in range(max(calls) + ESS_TIMEOUT + 10):
            status = limit.SetValue(calls[second]) if second in calls else None
            fault = args.fault if second == fault_second else None
            step(
                online=fault != "disconnect",
                refuse=fault == "refuse",
                lost_ack=fault == "lost-ack",
                reboot=fault == "reboot",
            )
            values = [unwrap_dbus_value(p.GetValue()) for p in fields.values()]
            writer.writerow([second, *values, status])


if __name__ == "__main__":
    main()
