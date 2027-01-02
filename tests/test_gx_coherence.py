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
