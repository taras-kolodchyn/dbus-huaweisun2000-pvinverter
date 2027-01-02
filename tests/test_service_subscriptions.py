"""Delivery gaps must never qualify a Victron Shadow decision."""

from collections import Counter
from types import SimpleNamespace

import pytest

from driver_lab.bus import FakeDBus
from dbus_huaweisun2000_pvinverter.gx_events import SIGNALS
from test_victron_shadow import SignallingBus, gx, observe
from dbus_huaweisun2000_pvinverter import shadow_coordinator, power_panel


class PartialBus(SignallingBus):
    connected = True

    def __init__(self, denied):
        super().__init__()
        self.denied = denied
        self.attempts = Counter()

    def add_signal_receiver(self, callback, **options):
        name = options["signal_name"]
        if name == "PropertiesChanged":
            name += options["path"]
        self.attempts[name] += 1
        if name in self.denied:
            raise PermissionError(name)
        return super().add_signal_receiver(callback, **options)

    def remove_signal_receiver(self, callback, **rule):
        # A rejected AddMatch may have failed before or after local registration.
        for entry in self.listeners.copy():
            handler, options = entry
            if handler is callback and all(options[k] == v for k, v in rule.items()):
                self.listeners.remove(entry)

    def call_on_disconnection(self, fn):
        self.disconnect = fn

    def get_is_connected(self):
        return self.connected


def rig(monkeypatch, denied, *, position=2):
    clock = SimpleNamespace(now=100)
    clock.monotonic = clock.time = lambda: clock.now
    monkeypatch.setattr(shadow_coordinator, "time", clock)
    bus = PartialBus(denied)
    reader = gx.VictronReader(bus, clock.monotonic)
    service = FakeDBus("lab")
    panel = []
    shadow = shadow_coordinator.ShadowCoordinator(
        service, reader, lambda: position, panel.append
    )

    def tick(t):
        clock.now = t
        shadow.poll()
        bus.respond()
        observe(shadow.victron, t)
        shadow.refresh()
        return panel[-1]

    return bus, reader, service.paths, tick


def test_one_denial_cannot_hide_a_short_bms_cut(monkeypatch):
    first = "PropertiesChanged/Ac/ActiveIn/ActiveInput"
    bus, reader, paths, tick = rig(monkeypatch, {first})
    tick(100)
    row = tick(104)
    assert row["Limit"] is row["ChargeBudget"] is None
    assert row["Reason"] == "signal-coverage"
    assert len(bus.listeners) == 21
    assert paths["/Diagnostics/GXSignals/" + first] == 0
    assert paths["/Diagnostics/GXSignals/PropertiesChanged/Info/MaxChargeCurrent"] == 1
    bus.signal(":1.2", "/Info/MaxChargeCurrent", 0, False)
    assert reader.snapshot is None
    bus.signal(":1.2", "/Info/MaxChargeCurrent", 320, False)
    assert paths["/Diagnostics/Shadow/Victron/Limit"] is None
    bus.denied.clear()
    assert tick(108)["Limit"] is None
    assert tick(112)["Limit"] == 11950
    assert paths["/Diagnostics/GXSignals/Complete"] == 1
    assert len(bus.listeners) == 22
    assert all(n == 1 for k, n in bus.attempts.items() if k != first)
    reader.close()
    reader.close()
    assert not bus.listeners


@pytest.mark.parametrize("grouped", [True, False])
def test_combined_failure_blocks_decisions_until_every_match_is_back(
    monkeypatch, grouped
):
    missing = {
        "NameOwnerChanged",
        "ItemsChanged",
        "PropertiesChanged/Dc/Battery/Soc",
        "PropertiesChanged/Info/MaxChargeCurrent",
        "PropertiesChanged/DeviceInstance",
        "PropertiesChanged/BatteryOperationalLimits/MaxChargeCurrent",
    }
    bus, reader, paths, tick = rig(monkeypatch, missing)
    tick(100)
    assert len(bus.listeners) == 16
    assert paths["/Diagnostics/GXSignals/Active"] == 16
    assert paths["/Diagnostics/GXSignals/Expected"] == 22
    assert paths["/Diagnostics/GXSignals/Complete"] == 0
    for key in missing:
        assert paths["/Diagnostics/GXSignals/" + key] == 0
    bus.denied = {"NameOwnerChanged"}
    assert tick(104)["Target"] is None
    assert len(bus.listeners) == 21
    bus.denied.clear()
    assert tick(108)["Limit"] is None
    assert tick(112)["Limit"] == 11950
    bus.signal(":1.0", "/Dc/Battery/Soc", 100, grouped)
    assert paths["/Diagnostics/Shadow/Victron/Limit"] is None
    assert paths["/Diagnostics/Shadow/Victron/ChargeBudget"] is None


def test_disconnection_revokes_pending_replies_and_requalifies(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, set())
    tick(100)
    assert tick(104)["Limit"] == 11950
    bus.connected = False
    bus.disconnect(bus)
    assert not bus.listeners
    assert paths["/Diagnostics/Shadow/Victron/Limit"] is None
    assert paths["/Diagnostics/GXSignals/Complete"] == 0
    assert tick(108)["Limit"] is None
    assert not bus.listeners
    bus.connected = True
    assert tick(112)["Limit"] is None
    assert tick(116)["Limit"] == 11950
    assert len(bus.listeners) == 22
    reader.poll(lambda: pytest.fail("reply delivered after close"))
    reader.close()
    bus.respond()
    assert reader.snapshot is None


def test_subscription_retries_are_bounded(monkeypatch):
    bus, reader, _, tick = rig(monkeypatch, {"ItemsChanged"})
    retried = []
    for t in range(100, 193):
        before = bus.attempts["ItemsChanged"]
        assert tick(t)["Limit"] is None
        if bus.attempts["ItemsChanged"] != before:
            retried.append(t - 100)
    assert retried == [0, 2, 6, 14, 30, 60, 90]
    assert len(bus.listeners) == 21


@pytest.mark.parametrize("language", ["en", "uk"])
def test_partial_coverage_has_a_localized_blocker(language):
    row = power_panel.view(
        shadow=True,
        position=2,
        language=language,
        watts=30000,
        gx=dict(State="gx-unavailable", Reason="signal-coverage"),
    )
    assert "signal-coverage" in row["Reasons"]
    assert row["PowerControl"] == row["EssControl"] == 0
    assert power_panel.message("signal-coverage", "uk") != power_panel.message(
        "signal-coverage", "en"
    )


@pytest.mark.parametrize("missing", sorted(SIGNALS))
def test_each_single_denial_clears_the_entire_gx_decision(monkeypatch, missing):
    bus, reader, paths, tick = rig(monkeypatch, {missing})
    tick(100)
    row = tick(104)
    assert reader.snapshot is not None  # Double reads still verify raw values.
    assert row["Reason"] == "signal-coverage"
    assert row["Limit"] is row["Target"] is row["ChargeBudget"] is None
    assert paths["/Diagnostics/GXSignals/Active"] == 21
    assert reader.signals == SIGNALS - {missing}
    bus.signal(":1.2", "/Info/MaxChargeCurrent", 0, False)
    bus.signal(":1.2", "/Info/MaxChargeCurrent", 320, False)
    assert paths["/Diagnostics/Shadow/Victron/Limit"] is None
    bus.denied.clear()
    assert tick(108)["Limit"] is None
    assert tick(112)["Limit"] == 11950
    assert len(bus.listeners) == 22


def test_rejected_local_receiver_removed_before_retry(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, set())
    add = bus.add_signal_receiver

    def reject_after_add(callback, **rule):
        match = add(callback, **rule)
        if rule["signal_name"] == "ItemsChanged":
            raise PermissionError()
        return match

    def remove(callback, **rule):
        bus.listeners.remove((callback, {**rule, "sender_keyword": "sender"}))

    bus.add_signal_receiver = reject_after_add
    bus.remove_signal_receiver = remove
    tick(100)
    assert len(bus.listeners) == 21
    bus.add_signal_receiver = add
    tick(104)
    assert len(bus.listeners) == 22
    reader.close()
    bus.disconnect(bus)
    reader.poll(lambda: pytest.fail("poll after shutdown"))
    assert not bus.listeners


def test_cleanup_failure_does_not_skip_other_receivers(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, {"ItemsChanged"})

    def failed(*args, **kwargs):
        raise RuntimeError()

    bus.remove_signal_receiver = failed
    tick(100)
    bus.listeners.pop()
    reader.close()
    assert not bus.listeners
    assert not reader.signals


def test_missing_match_is_not_counted_as_registered(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, set())
    bus.add_signal_receiver = lambda *args, **kwargs: None
    tick(100)
    assert tick(104)["Limit"] is None
    assert not reader.signals
    assert paths["/Diagnostics/GXSignals/Active"] == 0


def test_gap_does_not_publish_unverified_time(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, {"ItemsChanged"})
    tick(100)
    assert paths["/Diagnostics/Shadow/Victron/GxTimestamp"] is None
    bus.connected = False
    bus.disconnect(bus)
    assert paths["/Diagnostics/GXSignals/Active"] == 0
    assert paths["/Diagnostics/Shadow/Victron/LastUpdateTimestamp"] is None


@pytest.mark.parametrize(
    "source,active,expected",
    [(1, 1, 11950), (240, 240, 16000), (2, 0, 0)],
)
def test_missing_owner_and_aggregate_match_block_each_ac_out_mode(
    monkeypatch, source, active, expected
):
    bus, reader, paths, tick = rig(
        monkeypatch, {"NameOwnerChanged", "ItemsChanged"}, position=1
    )
    bus.values[":1.0", "/Ac/ActiveIn/Source"] = source
    bus.values[":1.4", "/Ac/ActiveIn/ActiveInput"] = active
    tick(100)
    row = tick(104)
    assert row["Limit"] is row["Target"] is row["ChargeBudget"] is None
    bus.denied.clear()
    first = tick(108)
    if source == 2:
        assert first["Limit"] == 0
    else:
        assert first["Limit"] is None
    assert tick(112)["Limit"] == expected


def test_no_poll_during_recovery_can_reuse_an_unprotected_snapshot():
    bus = PartialBus({"ItemsChanged"})
    now = 0
    reader = gx.VictronReader(bus, lambda: now)
    reader.poll(lambda: None)
    bus.respond()
    assert reader.snapshot is not None
    bus.denied.clear()
    now = 2
    reader.poll(lambda: None)
    assert reader.signals == SIGNALS
    assert reader.snapshot is None
    bus.respond()
    assert reader.snapshot.started == now
