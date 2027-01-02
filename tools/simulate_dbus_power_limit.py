"""Exercise Venus /Ac/PowerLimit on a disposable private bus with synthetic PV."""

from __future__ import annotations

import argparse
import csv
import sys
import threading
from concurrent.futures import Future
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any
    from dbus.bus import BusConnection
    from vedbus import VeDbusService
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service
    from ess_dongle import TimedDongle
    from ess_timed_site import TimedModel
    from simulation_types import LabSite, Row

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/opt/victronenergy/dbus-systemcalc-py/ext/velib_python")

from private_dbus import (  # noqa: E402
    private_bus,
    drain_private_bus,
    stop_private_loop,
    unexport_service,
)
from simulate_venus_ess import ESS_TIMEOUT, add_control_options  # noqa: E402
from ess_ownership import Ownership  # noqa: E402
from ess_lab_paths import PHASE_POWERS  # noqa: E402
from ess_power_model import (  # noqa: E402
    PowerLimitModel,
    Supply,
    LIMIT,
    DIAG,
    RATING,
)

__all__ = [
    "SERVICE",
    "BUS_ITEM",
    "DIAG",
    "LIMIT",
    "RATING",
    "PHASE_POWERS",
    "PowerLimitModel",
    "Supply",
    "power_limit_lab",
    "private_bus",
    "drain_private_bus",
    "stop_private_loop",
]

SERVICE = "com.victronenergy.pvinverter.simulation"
BUS_ITEM = "com.victronenergy.BusItem"
HUB_SERVICE = "com.victronenergy.hub4"


@dataclass
class _ControllerWriter:
    """Keep the controller's second D-Bus connection bound for one session."""

    guard: Ownership
    writer: str | None = None

    def changed(self, name: str, old: str, new: str) -> None:
        if name == HUB_SERVICE:
            self.guard.update(new or None)
        elif name == self.writer and name != self.guard.owner and not new:
            self.guard.stop("writer-lost")

    def authorize_sender(
        self,
        sender: str | None,
        verify: Callable[[str | None, str | None], bool] | None,
    ) -> str | None:
        # Only the pinned Qt controller fixture can attest two connections.
        # Without that attestation the model checks the original unique name.
        if self.guard.blocked or verify is None:
            return sender
        if not verify(self.guard.owner, sender):
            self.guard.stop("foreign-sender")
        elif self.writer is not None and sender != self.writer:
            self.guard.stop("writer-replaced")
        else:
            self.writer = sender
            return self.guard.owner
        return sender


class _LabSession:
    """Serialize requests and simulation ticks on the private GLib thread."""

    def __init__(
        self,
        model: PowerLimitModel | TimedModel,
        server: BusConnection,
        site: LabSite | None,
        expose_limit: bool,
        modbus: bool,
    ) -> None:
        self.exports = ExitStack()
        self.model = model
        self.server = server
        self.site = site
        self.expose_limit = expose_limit
        self.modbus = modbus
        self.writer = _ControllerWriter(model.ownership) if model.ownership else None
        if self.writer:
            match = server.add_signal_receiver(
                self.writer.changed,
                signal_name="NameOwnerChanged",
                dbus_interface="org.freedesktop.DBus",
                bus_name="org.freedesktop.DBus",
            )

            self.exports.callback(match.remove)

    def check_owner(self) -> None:
        if self.writer is None:
            return
        import dbus

        try:
            owner = self.server.get_name_owner(HUB_SERVICE)
        except dbus.DBusException:
            owner = None
        guard = self.writer.guard
        guard.update(owner)
        writer = self.writer.writer
        if writer and not self.server.name_has_owner(writer):
            guard.stop("writer-lost")
        verify = getattr(self.site, "controller_sender", None)
        if (
            not guard.blocked
            and verify is not None
            and not verify(owner, writer or owner)
        ):
            guard.stop("unverified-controller")

    def request(self, value: Any, sender: str | None) -> int:
        from ve_utils import unwrap_dbus_value

        self.check_owner()
        if self.writer:
            sender = self.writer.authorize_sender(
                sender, getattr(self.site, "controller_sender", None)
            )
        accepted = self.model.request(unwrap_dbus_value(value), sender=sender)
        if self.site is not None:
            self.site.request(self.model.second, value, accepted)
        return 0 if accepted else 2

    def publish(self, driver: DbusSun2000Service) -> None:
        model = self.model
        if isinstance(model, PowerLimitModel) or model.new_sample:
            driver._update()
        with driver._dbusservice as service:
            if self.expose_limit:
                for path, value in model.paths.items():
                    service[path] = value
            if model.pv is None:
                for path in ("/Ac/Power", *PHASE_POWERS):
                    service[path] = None
        if self.site is not None and (
            not isinstance(model, PowerLimitModel) or model.pv is not None
        ):
            self.site.publish(model)

    def poll(self, driver: DbusSun2000Service, **kwargs: Any) -> Row | None:
        self.check_owner()
        model = self.model
        if isinstance(model, PowerLimitModel):
            sample = self.site.sample if self.site is not None else None
            model.step(sample_site=sample, **kwargs)
        else:
            if self.site is None:
                raise RuntimeError("Missing site for timed simulation")
            model.step(sample_site=self.site.sample, **kwargs)
        self.publish(driver)
        if not self.modbus:
            return None
        if not isinstance(model, PowerLimitModel):
            raise RuntimeError("Missing private loopback transport")
        return model.dongle_snapshot()

    def step(self, driver: DbusSun2000Service, **kwargs: Any) -> Row | None:
        from gi.repository import GLib

        done: Future[Row | None] = Future()

        def poll() -> bool:
            try:
                done.set_result(self.poll(driver, **kwargs))
            except Exception as exc:
                done.set_exception(exc)
            return False

        GLib.idle_add(poll)
        return done.result(timeout=5)


def _initial_value(path: str, value: Any) -> Any:
    if path == "/Mgmt/Connection":
        return "Simulation only"
    if path == "/Connected":
        return 0
    if path == "/Ac/MaxPower":
        return RATING
    if path == "/Ac/Power" or path in PHASE_POWERS:
        return None
    return value


def _service_factory(session: _LabSession) -> Callable[..., VeDbusService]:
    import dbus
    from vedbus import VeDbusItemExport, VeDbusService

    class LimitItem(VeDbusItemExport):
        # dbus-python caches decorated methods globally. Do not capture
        # a session in the cached SetValue closure.
        owner = session

        # The standard setter skips equal writes and echoes new ones immediately.
        @dbus.service.method(
            BUS_ITEM, in_signature="v", out_signature="i", sender_keyword="sender"
        )
        def SetValue(self, value: Any, sender: str | None = None) -> int:
            return self.owner.request(value, sender)

    class SimulationService(VeDbusService):
        def add_path(self, path: str, value: Any, **kwargs: Any) -> Any:
            kwargs["writeable"] = path == LIMIT
            if path == LIMIT:
                kwargs["itemtype"] = LimitItem
                kwargs["gettextcallback"] = lambda _, w: (
                    "---" if w is None else f"{w} W"
                )
            value = _initial_value(path, value)
            return super().add_path(path, value, **kwargs)

    def factory(name: str, *, register: bool) -> SimulationService:
        service = SimulationService(name, bus=session.server, register=register)
        session.exports.callback(unexport_service, service)
        if session.expose_limit:
            for path, value in session.model.paths.items():
                service.add_path(path, value)
        return service

    return factory


def _lab_model(
    timing: TimedDongle | None,
    site: LabSite | None,
    modbus: bool,
    position: int,
    expose_limit: bool,
    options: Row,
) -> PowerLimitModel | TimedModel:
    if options.get("source_policy") and (position != 1 or not expose_limit):
        raise ValueError("Source recovery lab requires the AC-Out limit path")
    if timing is None:
        return PowerLimitModel(**options)
    if modbus or options or not expose_limit or site is None:
        raise ValueError("Timed ESS uses its own private transport and site")
    from ess_timed_site import TimedModel as TimedSite

    return TimedSite(timing)


@contextmanager
def power_limit_lab(
    *,
    modbus: bool = False,
    position: int = 1,
    expose_limit: bool = True,
    site: LabSite | None = None,
    timing: TimedDongle | None = None,
    **options: Any,
) -> Iterator[tuple[Callable[[str], Any], Callable[..., Row | None]]]:
    """Run the driver's PV service and an independent client on a private bus."""
    import dbus
    from gi.repository import GLib
    from dbus_huaweisun2000_pvinverter.main import DbusSun2000Service, _build_dbus_paths

    model = _lab_model(timing, site, modbus, position, expose_limit, options)

    def item(path: str) -> Any:
        return dbus.Interface(client.get_object(SERVICE, path), BUS_ITEM)

    def step(**kwargs: Any) -> Row | None:
        return session.step(driver, **kwargs)

    settings = dict(
        smart_meter=0,
        shadow_mode=0,
        position=position,
        update_time_ms=1000,
        custom_name="SUN2000 simulation",
    )
    transport = (
        model.loopback()
        if modbus and isinstance(model, PowerLimitModel)
        else nullcontext()
    )
    with private_bus() as address, transport:
        server = dbus.bus.BusConnection(address)
        client = dbus.bus.BusConnection(address)
        session = _LabSession(model, server, site, expose_limit, modbus)
        loop = GLib.MainLoop()
        worker = threading.Thread(target=loop.run, daemon=True)
        try:
            # The private lab only implements the services exercised with all
            # optional diagnostics disabled.
            lab_settings: Any = SimpleNamespace(
                get=settings.get, get_vrm_instance=lambda: 1
            )
            lab_pv: Any = SimpleNamespace(getData=lambda: model.pv)
            driver = DbusSun2000Service(
                SERVICE,
                lab_settings,
                _build_dbus_paths(),
                lab_pv,
                service_factory=_service_factory(session),
                timeout_add=lambda *_: None,
            )
            if site is not None:
                site.register(address, client, server)
            worker.start()
            yield item, step
        finally:
            stop_private_loop(
                loop, worker, client, server, site=site, exports=session.exports
            )


def main() -> None:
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
