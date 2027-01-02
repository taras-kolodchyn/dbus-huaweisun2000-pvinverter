"""Interleave GX replies, changes and late events on one selected BMS."""

import os
from random import Random

from hypothesis import given, settings, strategies as st
from test_victron_shadow import SignallingBus, gx, observe, VictronShadow


@settings(
    max_examples=1500 if os.environ.get("HUAWEI_STRESS") == "1" else 125,
    deadline=None,
    print_blob=True,
)
@given(
    seed=st.integers(min_value=0, max_value=2**32 - 1),
    island=st.booleans(),
    grouped=st.booleans(),
    transient=st.booleans(),
    signal=st.booleans(),
)
def test_out_of_order_gx_replies_cannot_revive_revoked_charge_budget(
    seed, island, grouped, transient, signal
):
    bus = SignallingBus()
    if island:
        bus.values[":1.0", "/Ac/ActiveIn/Source"] = 240
        bus.values[":1.4", "/Ac/ActiveIn/ActiveInput"] = 240
    now = 100
    reader = gx.VictronReader(bus, lambda: now)
    model = VictronShadow()
    decisions = []

    def publish():
        row = model.evaluate(now, reader.snapshot, 1 if island else 2)
        decisions.append(row["Limit"])

    for now in (100, 106):
        observe(model, now)
        reader.poll(publish)
        bus.respond()
    held = 16000 if island else 11950
    assert decisions == [None, held]

    now = 112
    observe(model, now)
    reader.poll(publish)
    rng = Random(seed)
    cutoff = (":1.2", "/Info/MaxChargeCurrent")
    changed = False
    delayed = []
    while bus.pending:
        service, path, method, args, ok, _ = bus.pending.pop(
            rng.randrange(len(bus.pending))
        )
        value = bus.answer(service, path, method, args)
        if not changed and (service, path) == cutoff:
            changed = True
            bus.values[cutoff] = 0
            if signal:
                bus.signal(*cutoff, 0, grouped)
                if transient:
                    bus.values[cutoff] = 320
                    bus.signal(*cutoff, 320, grouped)
        ok(value)
        delayed.append((ok, value))
    assert changed and decisions == [None, held, None]
    assert reader.snapshot is None

    for now in (118, 124):
        observe(model, now)
        reader.poll(publish)
        rng.shuffle(delayed)
        for callback, value in delayed:
            callback(value)
        bus.respond()
    expected = held if signal and transient else (3000 if island else 8950)
    assert decisions == [None, held, None, None, expected]


EVENTS = (
    (":1.2", "/Connected", 0),
    (":1.4", "/Connected", 0),
    (":1.0", "/Ac/ActiveIn/Source", 240),
    (":1.4", "/Ac/ActiveIn/ActiveInput", 240),
    (":1.0", "/ActiveBmsService", gx.PREFIX + "battery.b"),
    (":1.0", "/VebusService", gx.PREFIX + "vebus.b"),
    (":1.0", "/Control/BmsParameters", 0),
    (":1.6", "/Connected", 0),
    (":1.7", "/DeviceInstance", 299),
    (":1.1", "/Settings/SystemSetup/AcInput2", 2),
)


def transition(event, grouped, when, seed):
    bus = SignallingBus()
    now = 100
    reader = gx.VictronReader(bus, lambda: now)
    model = VictronShadow()
    results = []

    def publish():
        row = model.evaluate(now, reader.snapshot, 2)
        results.append((row["Limit"], row["ChargeBudget"]))

    def poll():
        observe(model, now)
        reader.poll(publish)
        bus.respond()

    for now in (100, 106):
        poll()
    assert results[-1] == (11950, 13000)
    now = 106.1
    if when:
        reader.poll(publish)
        rng = Random(seed)
        for _ in range(when):
            service, path, method, args, ok, _ = bus.pending.pop(
                rng.randrange(len(bus.pending))
            )
            ok(bus.answer(service, path, method, args))

    def owner_change(name, old, new):
        for callback, options in bus.listeners:
            if options["signal_name"] == "NameOwnerChanged":
                callback(name, old, new)

    owner_change(bus.names[3], ":1.3", "")
    bus.signal(":1.3", "/Connected", 0, grouped)
    bus.signal(":1.4", "/Connected", 1, grouped)
    assert len(results) == 2
    if isinstance(event, int):
        name = bus.names[event]
        owner_change(name, bus.owners[name], "")
        assert results[-1] == (None, None)
        now += 0.3
        owner_change(name, "", bus.owners[name])
    else:
        owner, path, cut = event
        previous = bus.answer(owner, path, "GetValue", ())
        assert previous != cut
        bus.signal(owner, path, cut, grouped)
        assert results[-1] == (None, None)
        now += 0.3
        bus.signal(owner, path, previous, grouped)
    assert results[-1] == (None, None)
    stale, bus.pending = bus.pending, []
    now = 112
    poll()
    assert results[-1][0] is None
    for *_, ok, error in stale:
        ok(777)
        error(RuntimeError())
    assert len(results) == 4
    now = 118
    poll()
    assert results[-1] == (11950, 13000)


def test_transient_topology_changes_cannot_leave_a_held_limit():
    for event in EVENTS + (0, 1, 2, 4, 6, 7):
        for grouped in (False, True):
            transition(event, grouped, 0, 0)


@settings(
    max_examples=1500 if os.environ.get("HUAWEI_STRESS") == "1" else 125, deadline=None
)
@given(
    event=st.sampled_from(EVENTS + (0, 1, 2, 4, 6, 7)),
    grouped=st.booleans(),
    when=st.integers(min_value=1, max_value=60),
    seed=st.integers(min_value=0, max_value=2**32 - 1),
)
def test_short_outage_invalidates_inflight_replies(event, grouped, when, seed):
    transition(event, grouped, when, seed)


def test_ignore_unselected_sources_and_revoke_on_new_mppt():
    bus = SignallingBus()
    reader = gx.VictronReader(bus, lambda: 100)
    results = []
    reader.poll(lambda: results.append(reader.snapshot))
    bus.respond()
    bus.signal(":1.3", "/ActiveBmsService", bus.names[3], False)
    bus.signal(":1.0", "/ActiveBmsService", bus.battery, True)
    bus.signal(":1.5", "/Connected", 0, True)
    # SOC movement does not create a new limit or invalidate topology.
    bus.signal(":1.0", "/Dc/Battery/Soc", 95, False)
    for callback, options in bus.listeners:
        if options["signal_name"] == "ItemsChanged":
            callback(None, sender=":1.2")
    assert len(results) == 1 and results[0] is not None
    for callback, options in bus.listeners:
        if options["signal_name"] == "NameOwnerChanged":
            callback(gx.PREFIX + "solarcharger.extra", "", ":1.90")
    assert len(results) == 2 and results[-1] is None
