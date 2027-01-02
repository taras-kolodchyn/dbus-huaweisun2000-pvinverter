"""Exercise registration failures before and after local callback installation."""

import gc
import weakref

import pytest

from dbus_huaweisun2000_pvinverter.gx_events import GXEvents, SIGNALS
from test_service_subscriptions import PartialBus, rig


class RejectingBus(PartialBus):
    """Fail AddMatch *after* attaching, then independently fail cleanup."""

    reject = True
    locked = True

    def __init__(self, member):
        super().__init__(set())
        self.member = member

    def add_signal_receiver(self, callback, **options):
        match = super().add_signal_receiver(callback, **options)
        if self.reject and options["signal_name"] == self.member:
            raise PermissionError("AddMatch")
        return match

    def remove_signal_receiver(self, callback, **rule):
        if self.locked:
            raise RuntimeError("receiver cleanup unavailable")
        super().remove_signal_receiver(callback, **rule)


@pytest.mark.parametrize(
    "member", ["NameOwnerChanged", "ItemsChanged", "PropertiesChanged"]
)
def test_day_of_failed_cleanup_does_not_duplicate_receivers(member):
    bus = RejectingBus(member)
    events = GXEvents(bus, lambda: None)
    events.ensure(0)
    expected = 2 if member == "PropertiesChanged" else 21
    assert len(events.active) == expected
    for now in range(2, 86400, 2):
        events.ensure(now)
    assert len(bus.listeners) == 22
    assert max(bus.attempts.values()) == 1
    bus.reject = False
    events.ensure(86400)
    assert len(events.active) == expected
    bus.locked = False
    events.ensure(86429)
    assert len(events.active) == expected
    events.ensure(86430)
    assert events.active == SIGNALS
    assert len(bus.listeners) == 22
    events.close()
    assert not bus.listeners


def test_failed_cleanup_cannot_keep_a_closed_reader_alive():
    bus = RejectingBus("ItemsChanged")
    events = GXEvents(bus, lambda: None)
    events.ensure(0)
    events.close()
    ref = weakref.ref(events)
    del events
    gc.collect()
    assert ref() is None


def test_close_retries_unconfirmed_cleanup():
    bus = RejectingBus("ItemsChanged")
    events = GXEvents(bus, lambda: None)
    events.ensure(0)
    bus.locked = False
    events.close()
    assert not bus.listeners
    assert not events.ensure(200)
    assert not bus.listeners


def test_old_signal_cannot_revoke_a_new_session(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, set())
    tick(100)
    assert tick(104)["Limit"] == 11950
    saved = tuple(bus.listeners)
    bus.disconnect(bus)
    assert not reader.signals
    assert tick(108)["Limit"] is None
    assert tick(112)["Limit"] == 11950
    path = "/Info/MaxChargeCurrent"
    limit = "/Diagnostics/Shadow/Victron/Limit"
    for callback, rule in saved:
        if rule["signal_name"] == "ItemsChanged":
            callback({path: {"Value": 0}}, sender=":1.2")
        elif rule["signal_name"] == "NameOwnerChanged":
            callback(bus.battery, ":1.2", "")
        elif rule["path"] == path:
            callback({"Value": 0}, sender=":1.2")
        assert paths[limit] == 11950
    bus.signal(":1.2", path, 0, True)
    assert paths[limit] is None


def test_failed_match_removal_blocks_only_its_rule_until_cleanup(monkeypatch):
    bus, reader, paths, tick = rig(monkeypatch, set())
    add = bus.add_signal_receiver
    locked = True

    def sticky(callback, **options):
        match = add(callback, **options)
        if options["signal_name"] == "ItemsChanged":
            remove = match.remove

            def release():
                if locked:
                    raise RuntimeError("not removed")
                remove()

            match.remove = release
        return match

    bus.add_signal_receiver = sticky
    tick(100)
    assert tick(104)["Limit"] == 11950
    bus.disconnect(bus)
    assert tick(108)["Limit"] is None
    assert paths["/Diagnostics/GXSignals/Active"] == 21
    assert len(bus.listeners) == 22
    locked = False
    assert tick(112)["Limit"] is None
    assert tick(116)["Limit"] == 11950
    assert len(bus.listeners) == 22
    reader.close()
    assert not bus.listeners


def test_disconnection_notification_stops_after_close():
    bus = PartialBus(set())
    revoked = []
    events = GXEvents(bus, lambda: revoked.append(True))
    events.ensure(0)
    bus.disconnect(bus)
    assert revoked == [True]
    events.close()
    bus.disconnect(bus)
    assert revoked == [True]
    del events
    bus.disconnect(bus)
    assert revoked == [True]


def test_retry_clock_and_reconnect_are_independent():
    bus = PartialBus({"ItemsChanged"})
    events = GXEvents(bus, lambda: None)
    for now in range(93):
        events.ensure(now)
        assert bus.attempts["ItemsChanged"] == sum(
            t <= now for t in (0, 2, 6, 14, 30, 60, 90)
        )
    bus.connected = False
    assert not events.ensure(93)
    assert not bus.listeners
    bus.connected = True
    events.ensure(94)
    bus.denied.clear()
    events.ensure(96)
    assert events.active == SIGNALS
    events.close()


def test_each_live_rule_delivers_the_arguments_expected_by_dbus():
    bus = PartialBus(set())
    events = GXEvents(bus, lambda: None)
    events.ensure(0)
    for callback, rule in bus.listeners:
        if rule["signal_name"] == "NameOwnerChanged":
            assert "sender_keyword" not in rule
            callback(bus.battery, ":1.2", "")
        else:
            assert rule["sender_keyword"] == "sender"
            callback({}, sender=":1.2")
    events.close()


def test_rejected_listener_is_removed_before_the_next_signal():
    bus = RejectingBus("ItemsChanged")
    bus.locked = False
    events = GXEvents(bus, lambda: None)
    events.ensure(0)
    assert len(bus.listeners) == len(events.active) == 21
    bus.reject = False
    events.ensure(2)
    assert len(bus.listeners) == len(events.active) == 22
    events.close()
    assert not bus.listeners
