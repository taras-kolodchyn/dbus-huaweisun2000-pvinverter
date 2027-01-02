"""Exercise read-only Shadow recovery across independent GX, BMS and PV faults."""

from itertools import permutations
import os
from types import SimpleNamespace

from hypothesis import settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule
import pytest

from dbus_huaweisun2000_pvinverter import shadow_coordinator
from dbus_huaweisun2000_pvinverter.victron_reader import VictronReader
from driver_lab.bus import FakeDBus
from test_power_shadow import meter, pv
from test_service_subscriptions import PartialBus

ROOT = "/Diagnostics/Shadow/Victron/"
BMS = (":1.2", "/Connected")
LINKS = ("gx", "bms", "modbus")


class ShadowSite:
    """Deliver synthetic samples through the coordinator and public diagnostics."""

    def __init__(self):
        self.now = 100
        self.gx = PartialBus(set())
        self.service = FakeDBus("offline")
        self.patch = pytest.MonkeyPatch()
        self.patch.setattr(shadow_coordinator, "time", self)
        self.reader = VictronReader(self.gx, self.monotonic)
        self.shadow = shadow_coordinator.ShadowCoordinator(
            self.service, self.reader, lambda: 2, lambda row: None
        )
        self.delayed = []
        self.prior = None
        self.down = set()
        self.pairs = 0

    def monotonic(self):
        return self.now

    time = monotonic

    def close(self):
        self.patch.undo()
        self.reader.close()
        assert not self.gx.listeners

    def disconnect(self):
        # Hold valid replies and a signal from the previous bus session.
        self.shadow.poll()
        self.delayed = [
            (ok, self.gx.answer(owner, path, method, args))
            for owner, path, method, args, ok, _ in self.gx.pending
        ]
        self.gx.pending.clear()
        for callback, options in self.gx.listeners:
            if options["signal_name"] == "ItemsChanged":
                self.prior = callback
        self.gx.connected = False
        self.gx.disconnect(self.gx)

    def replay(self):
        before = self.service.paths.copy()
        if self.prior:
            self.prior({"/Connected": {"Value": 0}}, sender=":1.2")
        for receive, value in reversed(self.delayed):
            receive(value)
        assert self.service.paths == before

    def change(self, down):
        if "gx" in down and self.gx.connected:
            self.disconnect()
        self.down = set(down)
        self.gx.connected = "gx" not in down
        self.gx.values[BMS] = int("bms" not in down)
        self.cycle()

    def cycle(self):
        self.now += 4
        self.shadow.poll()
        self.gx.respond()
        online = "modbus" not in self.down
        sample = SimpleNamespace(
            start=self.now, values=pv() if online else None, measured=online
        )
        self.shadow.observe(sample, meter(self.now) if online else None)
        self.pairs = 0 if self.down else self.pairs + 1
        self.check()

    def check(self):
        paths = self.service.paths
        if self.down or self.pairs < 2:
            assert paths[ROOT + "Limit"] is None
        else:
            assert paths[ROOT + "Limit"] == 11950
        if "gx" in self.down or "bms" in self.down:
            assert paths[ROOT + "ChargeBudget"] is None
        if self.down:
            assert paths[ROOT + "Target"] is None
        assert "/Ac/PowerLimit" not in paths
        assert len(self.gx.listeners) == (0 if "gx" in self.down else 22)


@pytest.mark.parametrize("order", list(permutations(LINKS)))
def test_partial_recovery_and_delayed_callbacks_cannot_confirm_a_limit(order):
    site = ShadowSite()
    try:
        site.cycle()
        site.cycle()
        site.change(LINKS)
        site.replay()
        for link in order:
            site.change(site.down - {link})
            site.replay()
        site.cycle()
        site.replay()
    finally:
        site.close()


class Outages(RuleBasedStateMachine):
    def __init__(self):
        super().__init__()
        self.site = ShadowSite()
        self.site.cycle()
        self.site.cycle()

    @rule(down=st.sets(st.sampled_from(LINKS)))
    def change_links(self, down):
        self.site.change(down)

    @rule()
    def receive_out_of_order_replies(self):
        self.site.replay()

    @rule()
    def sample(self):
        self.site.cycle()

    @rule()
    def recover(self):
        self.site.change(set())
        self.site.cycle()

    @invariant()
    def require_two_healthy_pairs(self):
        self.site.check()

    def teardown(self):
        self.site.close()


TestOutages = Outages.TestCase
TestOutages.settings = settings(
    max_examples=500 if os.environ.get("HUAWEI_STRESS") == "1" else 50,
    stateful_step_count=30,
    deadline=None,
    print_blob=True,
)
