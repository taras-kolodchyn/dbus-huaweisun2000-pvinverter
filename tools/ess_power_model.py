"""Synthetic ESS plant and command feedback, independent of the D-Bus loop."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

import ess_transport
from ess_lab_paths import DIAG as DIAG, LIMIT as LIMIT, initial_paths, pv_sample
from ess_feedback import Feedback, VEBus, ac_return_cap, placement_room
from ess_inverter import SimulatedInverter
from ess_ownership import Ownership
from ess_planner import Supervisor
from ess_source_recovery import SourceRecovery
from ess_supply import RATING as RATING, Supply as Supply
from ess_telemetry import Balance, Evidence
from ess_watchdog import Plan
from simulate_smart_dongle import private_dongle

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import TypeGuard
    from simulate_smart_dongle import _Client
    from simulation_types import Row


class PowerLimitModel:
    """A request received before tick N belongs to simulated second N."""

    supervisor: SourceRecovery | Supervisor
    options: Row
    _dongle: _Client | None
    pending: float | None
    return_start: int | None
    supply: str | None
    last_charge: float | None
    pv: Row | None
    paths: Row

    SETTLED_TICKS = 5
    RECOVERY_SECONDS = 180

    def __init__(
        self,
        *,
        ceiling: int = RATING,
        available: float = 12000,
        gradient: float = 0.5,
        retained_limit: bool = False,
        readback_delay: int = 1,
        confirmation_seconds: int = 3,
        device_ttl: int = 10,
        release_margin: int | None = None,
        min_interval: int = 3,
        rise_hold: int | str = 30,
        response_delay: int = 0,
        source_policy: bool = False,
        dongle_guard: bool = False,
        check_inputs: bool = False,
        check_balance: bool = False,
        forecast: bool = False,
        adaptive: bool = False,
        continuous_feedback: bool = False,
        responsive: bool = False,
        anticipate: bool = False,
        guard_owner: bool = False,
    ) -> None:
        if type(guard_owner) is not bool:
            raise ValueError("Expected a boolean ownership guard")
        self.ownership = (
            Ownership(ceiling, confirmation_seconds) if guard_owner else None
        )
        self._validate_policy(
            check_balance,
            check_inputs,
            dongle_guard,
            forecast,
            adaptive,
            continuous_feedback,
            responsive,
            anticipate,
        )
        self.check_balance = check_balance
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
        ess_transport.validate_transport(
            dongle_guard,
            source_policy,
            readback_delay,
            ceiling,
            device_ttl,
            confirmation_seconds,
            release_margin,
            min_interval,
            rise_hold,
        )
        self.source_policy = source_policy
        self.pending = self.supply = None
        if source_policy:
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
        self.paths = initial_paths(
            self.ownership,
            source_policy=source_policy,
            check_inputs=check_inputs,
            adaptive=adaptive,
            forecast=forecast,
        )

    @staticmethod
    def _validate_policy(
        check_balance: bool,
        check_inputs: bool,
        dongle_guard: bool,
        forecast: bool,
        adaptive: bool,
        continuous_feedback: bool,
        responsive: bool,
        anticipate: bool,
    ) -> None:
        if type(check_balance) is not bool or (check_balance and not check_inputs):
            raise ValueError("Balance checks require checked source recovery")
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

    @contextmanager
    def loopback(self) -> Iterator[_Client]:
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

    def dongle_snapshot(self) -> Row:
        if self._dongle is None:
            raise RuntimeError("Missing private loopback transport")
        return self._dongle.snapshot()

    def request(self, watts: float, *, sender: str | None = None) -> bool:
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

    def recovery_window(
        self,
        f: Feedback | None,
        evidence: Evidence | None,
        power: float | None,
        readback: int | None,
    ) -> None:
        """End the extra allowance on five settled samples or a hard timeout."""
        if self.supply != "grid":
            self.grid_recovery = True
            self.return_start = None
            self.settled_ticks = 0
        elif self.grid_recovery:
            if self.return_start is None:
                self.return_start = self.second
            settled = (
                isinstance(self.supervisor, SourceRecovery)
                and self.supervisor.grid
                and self.supervisor.bound == readback == power
                and isinstance(f, Feedback)
                and f.valid(self.second, RATING)
                and f.position == 1
                and f.pv == power
                and f.battery >= 0
                and isinstance(f.ve, VEBus)
                and f.ve.active_input == 1
                and evidence is not None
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

    def checked_feedback(
        self, f: Feedback | None, evidence: Evidence, power: float | None
    ) -> TypeGuard[Feedback]:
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

    def grid_demand(
        self, snapshot: Supply, request: int | None, power: float, readback: int
    ) -> tuple[int, int | None, Feedback | None]:
        evidence, f = snapshot.evidence, snapshot.feedback
        sup = self.supervisor
        assert evidence is not None and isinstance(sup, SourceRecovery)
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
        assert grid_cap is not None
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

    def _evidence_issue(
        self,
        snapshot: Supply | None,
        readback: int | None,
        power: float | None,
        identity_ok: bool,
    ) -> str | None:
        if not identity_ok:
            return "identity-mismatch"
        if readback is None:
            return "offline"
        if self.supply == "unknown":
            return "invalid-source"
        if (
            not isinstance(snapshot, Supply)
            or not isinstance(snapshot.evidence, Evidence)
            or power is None
        ):
            return "missing-evidence"
        evidence = snapshot.evidence
        issue = evidence.issue(self.second, power, RATING, grid=self.supply == "grid")
        if issue or self.supply != "grid":
            return issue
        issue = snapshot.feedback_issue(self.second)
        if issue or not self.check_balance:
            return issue
        cross = snapshot.balance
        if not isinstance(cross, Balance):
            return "missing-balance"
        if (
            isinstance(snapshot.feedback, Feedback)
            and snapshot.feedback.position != cross.position
        ):
            return "position-disagreement"
        return cross.issue(self.second, power, evidence)

    def _checked_demand(
        self,
        snapshot: Supply | None,
        request: int | None,
        readback: int | None,
        power: float | None,
        identity_ok: bool,
    ) -> tuple[int | None, Feedback | None]:
        """Validate electrical evidence before granting any recovery headroom."""
        self.paths[DIAG + "RecoveryCapWatts"] = None
        issue = self._evidence_issue(snapshot, readback, power, identity_ok)
        self.paths[DIAG + "Evidence"] = issue or "valid"
        if issue:
            self.supply = "unknown"
            self.recovery_window(None, None, power, readback)
            return None, None

        assert snapshot is not None and snapshot.evidence is not None
        assert power is not None and readback is not None
        evidence = snapshot.evidence
        feedback = None
        if self.supply == "grid":
            cap, request, feedback = self.grid_demand(
                snapshot, request, power, readback
            )
        else:
            cap = min(RATING, evidence.load_cap_w + int(evidence.charge_w))
            self.recovery_window(snapshot.feedback, evidence, power, readback)
        if type(request) is int:
            request = min(request, cap)
        self.last_charge = evidence.charge_w
        return request, feedback

    def _planner_feedback(
        self, snapshot: Supply | None, feedback: Feedback | None, power: float | None
    ) -> Feedback | None:
        # A day-long grid run needs ordinary meter-based rises outside the
        # short recovery window. No extra discharge credit or forecast fit.
        if self.continuous_feedback and self.supply == "grid" and feedback is None:
            assert isinstance(snapshot, Supply) and snapshot.evidence is not None
            f = snapshot.feedback
            if self.checked_feedback(f, snapshot.evidence, power):
                feedback = f
        if (
            feedback is not None
            and self.adaptive
            and self.adaptive.steady
            and not self.grid_recovery
        ):
            feedback = replace(feedback, steady_load=True)
        return feedback

    def source_step(
        self,
        snapshot: Supply | None,
        readback: int | None,
        power: float | None,
        identity_ok: bool,
    ) -> Plan:
        sup = self.supervisor
        assert isinstance(sup, SourceRecovery)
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
                assert snapshot is not None and snapshot.grid_w is not None
                request = min(request, snapshot.grid_w)
        elif self.supply == "island":
            assert snapshot is not None
            request = snapshot.island_w
        if self.check_inputs:
            request, feedback = self._checked_demand(
                snapshot, request, readback, power, identity_ok
            )
        if self.adaptive:
            if self.supply not in ("grid", "charge-cut"):
                self.adaptive.reset()
            self.paths[DIAG + "ReserveWatts"] = self.adaptive.watts
        self.paths[DIAG + "Supply"] = self.supply
        self.paths[DIAG + "RequestWatts"] = pending
        if self.forecast:
            self.forecast.observe(self.second, feedback, readback)
        feedback = self._planner_feedback(snapshot, feedback, power)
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
        online: bool = True,
        refuse: bool = False,
        lost_ack: bool = False,
        reboot: bool = False,
        sample_site: (
            Callable[[int, float, float], Supply | Feedback | None] | None
        ) = None,
        available: float | None = None,
        supply: Supply | None = None,
        dongle_event: tuple[str, int] | None = None,
    ) -> None:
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
        online, identity_ok, readback, power = ess_transport.observe(
            self.inverter, self._dongle, self.second, online, self.dongle_guard
        )
        if online and sample_site is not None:
            assert power is not None
            observed_site = sample_site(self.second, power, self.inverter.available)
        else:
            observed_site = supply if sample_site is None else None
        plan = self._plan(observed_site, readback, power, identity_ok, reboot)
        self._publish(plan, readback, power, online)
        command = plan.command_watts
        result = self._command(command, online, refuse, lost_ack, readback)
        self._record_result(plan, readback, result)
        if self._dongle is None:
            self.inverter.advance(self.second, None if refuse else command)
        else:
            self._dongle.advance()

    def _plan(
        self,
        site: Supply | Feedback | None,
        readback: int | None,
        power: float | None,
        identity_ok: bool,
        reboot: bool,
    ) -> Plan:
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
        elif isinstance(self.supervisor, SourceRecovery):
            plan = self.source_step(
                site if isinstance(site, Supply) else None,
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
                feedback=site if isinstance(site, Feedback) else None,
                power=power,
            )
            self.paths[DIAG + "RequestWatts"] = self.supervisor.accepted
            self.paths[DIAG + "DeadlineSecond"] = self.supervisor.deadline
            self.paths[DIAG + "ConfirmedSecond"] = self.supervisor.confirmed_at
            self.paths[DIAG + "FallbackState"] = self.supervisor.fallback_state
        return plan

    def _publish(
        self, plan: Plan, readback: int | None, power: float | None, online: bool
    ) -> None:
        guard = self.ownership
        planner = self.supervisor.planner
        ready = planner is not None and planner.online and not planner.blocked
        self.paths[LIMIT] = (
            readback if ready and not (guard and guard.blocked) else None
        )
        self.paths[DIAG + "State"] = plan.state
        self.paths[DIAG + "TargetWatts"] = plan.target_watts
        self.paths[DIAG + "CommandWatts"] = plan.command_watts
        self.paths[DIAG + "ReadbackWatts"] = readback
        self.pv = pv_sample(power if online else None)

    def _command(
        self,
        command: int | None,
        online: bool,
        refuse: bool,
        lost_ack: bool,
        readback: int | None,
    ) -> str:
        result = "none" if online else "offline"
        if command is not None:
            self.paths[DIAG + "CommandCount"] += 1
            result = ess_transport.dispatch(
                self._dongle, command, refuse=refuse, lost_ack=lost_ack
            )
            if isinstance(self.supervisor, SourceRecovery):
                assert readback is not None
                blocked = self.supervisor.check_write(result, command, readback)
                if blocked:
                    self.paths[LIMIT] = None
                    self.paths[DIAG + "State"] = blocked.state
                    self.paths[DIAG + "FallbackState"] = "protected"
        return result

    def _record_result(self, plan: Plan, readback: int | None, result: str) -> None:
        command = plan.command_watts
        guard = self.ownership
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
                if prediction
                and readback is not None
                and command == readback + prediction["step_w"]
                else None
            )
            self.paths[DIAG + "ForecastStepWatts"] = (
                self.prediction["step_w"] if self.prediction else None
            )
        if self.adaptive:
            self.adaptive.history.sent(command, result)
            self.paths[DIAG + "ForecastReason"] = self._forecast_reason(
                plan, readback, result
            )

    def _forecast_reason(self, plan: Plan, readback: int | None, result: str) -> str:
        command = plan.command_watts
        reason = self.forecast.reason if self.forecast else "reserve-only"
        if self.supply not in ("grid", "charge-cut"):
            reason = "not-grid"
        elif result not in ("ack", "none"):
            reason = result
        elif command is not None and readback is not None and command < readback:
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
        return reason
