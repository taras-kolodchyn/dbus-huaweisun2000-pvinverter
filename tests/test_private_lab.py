"""Exercise ESS session boundaries with in-memory D-Bus and GLib adapters."""

from contextlib import closing
import csv
from io import StringIO
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from offline_cli import TOOLS, run_tool

sys.path.insert(0, str(TOOLS))
import simulate_dbus_power_limit as lab  # noqa: E402


@pytest.fixture
def bus(monkeypatch):
    from driver_lab.bus import FakeDBus
    from driver_lab.service import m

    class Service(FakeDBus):
        def __del__(self):
            self.registered = False

        def add_path(self, path, initial=None, itemtype=None, **options):
            super().add_path(path, initial, **options)
            item = itemtype() if itemtype else SimpleNamespace()
            item.GetValue = lambda: self.paths[path]
            self.bus.items[path] = item
            self.bus.service = self

    server = Mock(items={})
    server.get_name_owner.return_value = ":owner"
    server.name_has_owner.return_value = True
    client = Mock()
    client.get_object.side_effect = lambda name, path: server.items[path]
    connect = Mock(side_effect=[server, client])
    daemon = MagicMock()
    daemon.__enter__.return_value = daemon
    daemon.stdout = StringIO("unix:path=/private/synthetic\n")
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=daemon))
    dbus = SimpleNamespace(
        bus=SimpleNamespace(BusConnection=connect),
        Interface=lambda proxy, interface: proxy,
        service=SimpleNamespace(method=lambda *args, **kw: lambda fn: fn),
        DBusException=LookupError,
    )
    context = Mock()
    context.iteration.return_value = False
    glib = SimpleNamespace(
        MainLoop=Mock(),
        MainContext=SimpleNamespace(default=lambda: context),
        idle_add=lambda fn: fn(),
    )
    modules = {
        "dbus": dbus,
        "dbus.mainloop.glib": SimpleNamespace(
            DBusGMainLoop=Mock(), threads_init=Mock()
        ),
        "gi.repository": SimpleNamespace(GLib=glib),
        "vedbus": SimpleNamespace(VeDbusService=Service, VeDbusItemExport=object),
        "ve_utils": SimpleNamespace(unwrap_dbus_value=lambda value: value),
        "dbus_huaweisun2000_pvinverter.main": m,
    }
    for key, module in modules.items():
        monkeypatch.setitem(sys.modules, key, module)
    return SimpleNamespace(
        server=server, client=client, daemon=daemon, connect=connect, context=context
    )


def test_read_only_session_never_exports_control_and_clears_stale_power(bus):
    with lab.power_limit_lab(expose_limit=False) as (item, step):
        service = bus.server.service
        assert lab.LIMIT not in service.paths
        assert service.paths["/Mgmt/Connection"] == "Simulation only"
        assert not any(meta["writeable"] for meta in service.meta.values())
        step()
        assert item("/Ac/Power").GetValue() == 12000
        step(online=False)
        for path in ("/Ac/Power", *lab.PHASE_POWERS):
            assert item(path).GetValue() is None
    bus.client.close.assert_called_once()
    bus.server.close.assert_called_once()
    bus.daemon.terminate.assert_called_once()


def test_lab_write_ack_does_not_publish_an_unobserved_value(bus):
    with lab.power_limit_lab() as (item, step):
        meta = bus.server.service.meta
        assert [k for k, v in meta.items() if v["writeable"]] == [lab.LIMIT]
        fmt = meta[lab.LIMIT]["gettextcallback"]
        assert fmt(None, None) == "---" and fmt(None, 9000) == "9000 W"
        limit = item(lab.LIMIT)
        assert limit.SetValue(9000) == 2
        step()
        assert limit.SetValue(9000) == 0
        step()
        assert limit.GetValue() == 30000
        step()
        assert limit.GetValue() == 9000
        assert item("/Ac/Power").GetValue() == 12000 - 30000 * 0.005


@pytest.mark.parametrize(
    "reason", ["writer-lost", "owner-lost", "unverified-controller"]
)
def test_lost_authority_blocks_later_requests_and_emits_no_command(bus, reason):
    site = Mock()
    site.sample.return_value = None
    site.controller_sender.return_value = True
    with lab.power_limit_lab(guard_owner=True, site=site) as (item, step):
        step()
        limit = item(lab.LIMIT)
        assert limit.SetValue(9000, ":writer") == 0
        if reason == "owner-lost":
            bus.server.get_name_owner.side_effect = LookupError()
        elif reason == "writer-lost":
            bus.server.name_has_owner.return_value = False
        else:
            site.controller_sender.return_value = False
        step()
        assert item(lab.DIAG + "Ownership").GetValue() == reason
        assert item(lab.DIAG + "CommandWatts").GetValue() is None
        assert limit.SetValue(0, ":writer") == 2
        site.request.assert_called_with(1, 0, False)
    site.close.assert_called_once()


def test_lab_rejects_a_nonprivate_address_before_connecting(bus):
    bus.daemon.stdout = StringIO("tcp:host=invalid\n")
    with pytest.raises(RuntimeError, match="private Unix"):
        with lab.power_limit_lab():
            pytest.fail("unexpected connection")
    bus.connect.assert_not_called()
    bus.daemon.terminate.assert_called_once()


def test_sample_failure_propagates_and_closes_both_connections(bus):
    with pytest.raises(ValueError, match="PV availability"):
        with lab.power_limit_lab() as (_, step):
            step(available=-1)
    bus.server.close.assert_called_once()
    bus.client.close.assert_called_once()


def test_site_shutdown_error_still_delivers_pending_disconnects(bus):
    pending, delivered = [], []
    bus.client.close.side_effect = lambda: pending.append("client")
    bus.server.close.side_effect = lambda: pending.append("server")

    def dispatch(block):
        assert not block
        if not pending:
            return False
        delivered.append(pending.pop())
        return True

    bus.context.iteration.side_effect = dispatch
    site = Mock()
    site.close.side_effect = RuntimeError("site failed to stop")
    with pytest.raises(RuntimeError, match="site failed to stop"):
        with lab.power_limit_lab(site=site):
            pass
    assert sorted(delivered) == ["client", "server"]
    assert not bus.server.service.registered


def test_continuously_ready_source_fails_shutdown_instead_of_hanging(bus, monkeypatch):
    bus.context.iteration.return_value = True
    with pytest.raises(TimeoutError, match="GLib"):
        with lab.power_limit_lab():
            monkeypatch.setattr("private_dbus.monotonic", Mock(side_effect=[0, 10]))


@pytest.mark.parametrize("stuck", [False, True])
def test_only_the_stopped_worker_can_hand_back_the_context(bus, stuck):
    events = []
    loop = SimpleNamespace(quit=lambda: events.append("quit"))
    worker = SimpleNamespace(
        is_alive=lambda: stuck or "joined" not in events,
        join=lambda timeout: events.append("joined"),
    )
    bus.client.close.side_effect = lambda: events.append("closed")
    bus.context.iteration.side_effect = lambda block: events.append("drained")

    if stuck:
        with pytest.raises(TimeoutError, match="worker"):
            lab.stop_private_loop(loop, worker, bus.client)
        assert events == ["quit", "joined"]
    else:
        lab.stop_private_loop(loop, worker, bus.client)
        assert events == ["quit", "joined", "closed", "drained"]


@pytest.mark.parametrize("fault", ["lost-ack", "refuse", "disconnect", "reboot"])
def test_csv_keeps_dispatch_separate_from_success(bus, fault):
    output = run_tool(
        "simulate_dbus_power_limit.py", "--request", 1, 9000, "--fault", fault
    )
    rows = list(csv.DictReader(StringIO(output)))
    assert rows[1]["set_value_result"] == "0"
    assert rows[1]["confirmed_second"] == ""
    if fault in ("disconnect", "reboot"):
        assert rows[1]["power_watts"] == rows[1]["command_watts"] == ""
    else:
        assert rows[1]["result"] == ("refused" if fault == "refuse" else fault)
        assert rows[1]["limit_watts"] == "30000"


@pytest.mark.parametrize(
    "options",
    [
        dict(guard_owner=1),
        dict(responsive=True),
        dict(anticipate=True),
        dict(readback_delay=0),
        dict(source_policy=True, ceiling=24000),
        dict(source_policy=True, confirmation_seconds=1),
        dict(source_policy=True, expose_limit=False),
        dict(source_policy=True, position=2),
        dict(timing=object()),
        dict(timing=object(), site=object(), modbus=True),
    ],
)
def test_incompatible_options_never_start_the_bus(bus, options):
    with pytest.raises(ValueError):
        with lab.power_limit_lab(**options):
            pytest.fail("unexpected connection")
    bus.connect.assert_not_called()
    subprocess.Popen.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [
        ("--fault-second", 1),
        ("--request", 1, 100, "--request", 1, 200),
        ("--request", 0, 0),
        ("--available-watts", 30001),
    ],
)
def test_malformed_schedule_is_rejected_before_starting_the_bus(bus, args):
    assert not run_tool("simulate_dbus_power_limit.py", *args, expected=2)
    subprocess.Popen.assert_not_called()


def test_timed_lab_loses_queued_command_when_owner_disappears(bus):
    from ess_dongle import TimedDongle

    site = Mock()
    site.sample.return_value = None
    site.controller_sender.return_value = True
    with closing(TimedDongle()) as timing:
        with lab.power_limit_lab(site=site, timing=timing) as (item, step):
            step()
            assert item(lab.DIAG + "Transport").GetValue() == "timed-memory"
            assert item(lab.LIMIT).SetValue(6000, ":owner") == 0
            bus.server.get_name_owner.side_effect = LookupError()
            step()
            assert item(lab.LIMIT).GetValue() is None
            assert timing.state == "owner-lost"
            assert timing.device.writes == []
            assert site.sample.call_count == 2


@pytest.mark.parametrize("fault,accepted", [("refuse", 0), ("lost_ack", 1)])
def test_loopback_keeps_unconfirmed_commands_out_of_dbus(bus, fault, accepted):
    with lab.power_limit_lab(modbus=True) as (item, step):
        first = step(available=10000)
        assert first["power_w"] == 10000
        limit = item(lab.LIMIT)
        assert limit.SetValue(6000) == 0
        result = step(**{fault: True})
        assert result["accepted"] == accepted
        assert limit.GetValue() != 6000
        assert item(lab.DIAG + "Result").GetValue() == (
            "lost-ack" if accepted else "refused"
        )
        step(dongle_event=("sun", 3000))
        assert item("/Ac/Power").GetValue() == 3000


def test_in_memory_lab_cannot_switch_transport_after_sampling():
    model = lab.PowerLimitModel()
    with pytest.raises(RuntimeError, match="Missing private loopback"):
        model.dongle_snapshot()
    model.step()
    with pytest.raises(RuntimeError, match="transport"):
        with model.loopback():
            pytest.fail("unexpected connection")
    with pytest.raises(ValueError, match="requires loopback"):
        model.step(dongle_event=("sun", 0))


def test_partial_registration_unexports_and_removes_owner_watch_before_close(bus):
    site = Mock()
    site.register.side_effect = RuntimeError("cannot start site")
    subscription = bus.server.add_signal_receiver.return_value

    def expect_cleanup():
        assert not bus.server.service.registered
        subscription.remove.assert_called_once_with()

    bus.server.close.side_effect = expect_cleanup
    with pytest.raises(RuntimeError, match="cannot start site"):
        with lab.power_limit_lab(site=site, guard_owner=True):
            pytest.fail("partial startup must abort")
    site.close.assert_called_once_with()
    bus.client.close.assert_called_once_with()
    bus.server.close.assert_called_once_with()
