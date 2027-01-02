from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from dbus_huaweisun2000_pvinverter import victron_reader as gx  # noqa: E402
from dbus_huaweisun2000_pvinverter.victron_shadow import VictronShadow  # noqa: E402
from simulate_victron_shadow import gx_sample, scenario  # noqa: E402


def observe(model, t, *, generation=12000, meter="active", fault=None):
    pair = None
    if meter:
        pair = {
            "State": meter,
            "GridPower": 0,
            "Generation": generation,
            "L1/GridPower": -1000,
            "L2/GridPower": 0,
            "L3/GridPower": 1000,
        }
    pv = {"/Ac/Power": generation, "/Ac/MaxPower": 30000}
    model.observe(t, pv, fault, pair)


def step(model, t, gx_values=None, position=1, **kwargs):
    observe(model, t, **kwargs)
    return model.evaluate(t, (t, gx_values or gx_sample()), position)


def ready(**changes):
    model = VictronShadow()
    data = gx_sample(**changes)
    first = step(model, 100, data)
    assert first["State"] == "recovering" and first["Limit"] is None
    return model, step(model, 106, data)


def test_source_transitions_and_recovery():
    rows = {r["Seconds"]: r for r in scenario(1)}
    assert rows[6]["Limit"] == 8950
    assert rows[12]["State"] == "meter-lost" and rows[12]["Limit"] is None
    assert rows[18]["State"] == "recovering"
    assert rows[24]["Limit"] == 16000 and rows[24]["MeterState"] == "read-error"
    assert rows[30]["Limit"] == 3000 and rows[30]["Reason"] == "battery-full"
    assert rows[36]["Limit"] == 0 and rows[36]["Backfeed"] == 3000
    assert rows[42]["Limit"] is None and rows[48]["Limit"] == 8950
    assert rows[61]["Watchdog"] == "timeout" and rows[61]["Limit"] is None
    assert rows[66]["Limit"] is None and rows[72]["Limit"] == 8950
    rows = {r["Seconds"]: r for r in scenario(2)}
    for t in (18, 24, 30, 36):
        assert rows[t]["State"] == "separate-input" and rows[t]["Limit"] is None


@pytest.mark.parametrize("mode,target", [(1, 11950), (2, 8950)])
@pytest.mark.parametrize(
    "state,label",
    [(1, "optimized-batterylife"), (9, "keep-charged"), (12, "optimized")],
)
def test_grid_modes_and_charge_budget(mode, target, state, label):
    _, row = ready(Hub4Mode=mode, BatteryLifeState=state)
    assert row["Limit"] == target and row["EssMode"] == label
    assert row["Mppt1/Power"] == 1000 and row["Mppt2/Power"] == 2000
    assert row["ChargeBudget"] == 13000
    _, row = ready(GridSetpoint=-500, ChargeCurrentLimit=100, BatteryPower=8000)
    assert row["ChargeBudget"] == 2000 and row["Limit"] == 9000
    _, row = ready(VebusChargeCurrentLimit=20, BatteryPower=8000)
    assert row["ChargeBudget"] == 1000 and row["Limit"] == 7950


def test_island_rejects_double_counting_and_latches_tighter_limit():
    island = dict(Source=240, ActiveInput=240, ChargeCurrentLimit=100)
    model, row = ready(**island)
    assert row["Limit"] == 5000
    no_room = gx_sample(**island, VebusChargeCurrentLimit=0)
    assert step(model, 112, no_room)["Limit"] == 3000
    for t in range(118, 148, 6):
        held = step(model, t, gx_sample(**island))
        assert held["Limit"] == 3000 and held["LimiterReason"] == "hold"
    assert step(model, 148, gx_sample(**island))["Limit"] == 5000
    full = gx_sample(**island, Soc=100)
    assert step(model, 154, full)["ChargeBudget"] == 0
    for i in (1, 2, 3):
        full[f"L{i}/OutputPower"] = -4000
    assert step(model, 160, full)["Limit"] == 0


def test_generator_uses_each_phase_and_never_inherits_grid_hold():
    model, _ = ready()
    gen = gx_sample(
        Source=2,
        ActiveInput=0,
        ChargeCurrentLimit=None,
        **{"L2/InputPower": 5000, "L3/InputPower": 100},
    )
    row = model.evaluate(107, (107, gen), 1)
    assert row["Limit"] == 0 and row["Backfeed"] == 1000
    assert model.evaluate(108, (108, gen), 2)["Limit"] is None
    assert model.evaluate(109, (109, gen), 0)["Limit"] == 0
    assert model.evaluate(110, (110, gx_sample()), 1)["Limit"] is None
    assert step(model, 112)["Limit"] is None
    assert step(model, 118)["Limit"] == 11950


@pytest.mark.parametrize(
    "key,value",
    [
        ("BmsControl", 0),
        ("BatteryConnected", 0),
        ("Soc", 101),
        ("Voltage", 0),
        ("Phases", 2),
        ("VebusConnected", 0),
        ("AcInput2", 2),
        ("Source", 0),
        ("ActiveInput", 240),
        ("Mppt1/Connected", 0),
        ("Mppt1/Instance", 280),
        ("Mppt2/Voltage", None),
        ("L3/OutputPower", None),
        ("Mppt2/Current", -1),
        ("ChargeCurrentLimit", -1),
        ("VebusChargeCurrentLimit", float("nan")),
        ("GridSetpoint", None),
        ("BatteryPower", None),
        ("Hub4Mode", 3),
        ("Hub", None),
        ("EssAssistant", None),
        ("BatteryLifeState", 0),
        ("DynamicEssError", 1),
    ],
)
def test_invalid_gx_data_discards_estimate_and_hold(key, value):
    model, _ = ready()
    row = step(model, 112, gx_sample(**{key: value}))
    assert row["State"] in ("gx-unavailable", "ess-unavailable")
    assert row["Limit"] is row["Target"] is None
    assert model.evaluate(113, (113, gx_sample()), 1)["Limit"] is None
    assert step(model, 118)["Limit"] is None
    assert step(model, 124)["Limit"] == 11950


def test_new_gx_or_pv_alone_cannot_confirm_a_pair():
    model = VictronShadow()
    data = gx_sample()
    step(model, 100, data)
    observe(model, 101)
    assert model.evaluate(101, (100, data), 1)["Limit"] is None
    assert model.evaluate(102, (102, data), 1)["Limit"] == 11950
    assert model.evaluate(108, (102, data), 1)["State"] == "gx-unavailable"
    for t in (109, 111):
        assert model.evaluate(t, (t, data), 1)["Limit"] is None
    assert step(model, 112)["State"] == "recovering"
    assert step(model, 118)["State"] == "grid"
    assert step(model, 120, fault="inverter-offline")["Watchdog"] == "lost"
    assert step(model, 122, meter=None)["Limit"] is None
    assert step(model, 124)["Limit"] is None
    assert step(model, 130)["Limit"] == 11950


def test_gx_can_tighten_but_never_raise_with_an_old_pv_reading():
    island = dict(Source=240, ActiveInput=240)
    model, row = ready(**island)
    assert row["Limit"] == 16000
    full = gx_sample(**island, Soc=100)
    assert model.evaluate(107, (107, full), 1)["Limit"] == 3000
    assert model.evaluate(108, (108, gx_sample(**island)), 1)["Limit"] == 3000
    full["L1/OutputPower"] = -4000
    waiting = model.evaluate(110, (110, full), 1)
    assert waiting["Limit"] is None and waiting["Reason"] == "waiting-for-pv"
    assert step(model, 112, full)["Limit"] == 2000


def test_reversed_input_assignment_and_grid_transfer():
    model, _ = ready()
    grid = gx_sample(ActiveInput=0, AcInput1=1, AcInput2=2)
    assert model.evaluate(107, (107, grid), 0)["Limit"] is None
    assert step(model, 112, grid, position=0)["State"] == "recovering"
    assert step(model, 118, grid, position=0)["Limit"] == 11950
    assert step(model, 124, grid, position=2)["State"] == "separate-input"
    gen = dict(grid, ActiveInput=1, Source=2)
    assert step(model, 130, gen, position=2)["Limit"] == 0


def test_meter_cadence_expiry_and_skew():
    model = VictronShadow()
    data = gx_sample()
    step(model, 100, data)
    for t in (102, 104):
        assert model.evaluate(t, (t, data), 1)["State"] == "recovering"
    assert step(model, 106)["Limit"] == 11950
    row = step(model, 109, generation=10000, meter=None)
    assert row["Generation"] == 12000 and row["Limit"] == 11950
    assert step(model, 112, meter=None)["Limit"] == 11950
    row = step(model, 119, meter=None)
    assert row["State"] == "meter-lost" and row["MeterState"] == "meter-timeout"
    assert row["Limit"] is None
    observe(model, 125)
    assert model.evaluate(125, (121, data), 1)["Reason"] == "waiting-for-gx"
    assert model.evaluate(129, (129, data), 1)["Reason"] == "unsynchronized"
    assert step(model, 131)["Limit"] is None
    assert step(model, 137)["Limit"] == 11950


class FakeBus:
    def __init__(self):
        self.pending = []
        self.calls = []

    def call_async(
        self, service, path, interface, method, signature, args, ok, error, timeout
    ):
        self.calls.append((service, path, method, signature, args, timeout))
        self.pending.append((service, path, method, args, ok, error))

    def respond(self, names):
        while self.pending:
            service, path, method, args, ok, error = self.pending.pop()
            if method == "GetNameOwner":
                ok(":1." + str(abs(hash(args[0]))))
                continue
            values = {
                "/org/freedesktop/DBus": names,
                "/ActiveBmsService": gx.PREFIX + "battery.selected",
                "/VebusService": gx.PREFIX + "vebus.selected",
                "/Dc/Battery/Soc": [],
                "/Dc/Battery/Voltage": float("inf"),
            }
            if path == "/Hub":
                error(Exception())
            elif path in (
                "/Dc/Battery",
                "/DynamicEss",
                "/Settings/CGwacs",
                "/Settings/SystemSetup",
                "/Ac",
                "/Dc/0",
            ):
                ok(
                    {
                        leaf[len(path) + 1 :]: values.get(leaf, 1)
                        for fields in (gx.SYSTEM, gx.SETTINGS, gx.VEBUS, gx.MPPT)
                        for leaf in fields.values()
                        if leaf.startswith(path + "/")
                    }
                )
            else:
                ok(values.get(path, 1))
            ok(777)  # A duplicate completion must be ignored.


def test_discovery_uses_selected_devices_only_and_read_methods_only():
    bus = FakeBus()
    reader = gx.VictronReader(bus, lambda: 5)
    events = []
    reader.poll(lambda: events.append(1))
    names = [
        gx.PREFIX + s
        for s in (
            "battery.selected",
            "battery.other",
            "vebus.selected",
            "solarcharger.b",
            "solarcharger.a",
        )
    ]
    bus.respond(names)
    stamp, values = reader.snapshot
    assert events == [1] and stamp == 5 and set(values) == set(gx.FIELDS)
    assert values["Soc"] is values["Hub"] is values["Voltage"] is None
    assert values["Mppt2/Connected"] == 1
    for service, path, method, signature, args, timeout in bus.calls:
        assert service != gx.PREFIX + "battery.other"
        if method == "GetNameOwner":
            assert signature == "s" and len(args) == 1
            assert args[0] != gx.PREFIX + "battery.other"
        else:
            assert (
                method in ("ListNames", "GetValue") and signature == "" and args == ()
            )
        assert timeout < 1
    reader.poll(lambda: events.append(2))
    bus.respond(names + [gx.PREFIX + "solarcharger.c"])
    assert reader.snapshot is None
    reader.poll(lambda: events.append(3))
    bus.respond(names + [gx.PREFIX + "solarcharger.c"])
    assert "Mppt1/Connected" not in reader.snapshot[1]


def test_polls_do_not_overlap_or_accept_late_replies():
    t = 0
    bus = FakeBus()
    reader = gx.VictronReader(bus, lambda: t)
    events = []
    reader.poll(lambda: events.append(0))
    t = 1
    reader.poll(lambda: events.append(1))
    assert len(bus.calls) == 3
    t = 2
    reader.poll(lambda: events.append(2))
    bus.respond([])
    assert events == [2] and reader.snapshot[0] == 2
    reader.poll(lambda: events.append(3))
    t = 5
    bus.respond([])
    assert events == [2, 3] and reader.snapshot is None


def test_synchronous_gx_errors_complete_poll_without_retaining_old_values():
    class LostBus:
        def call_async(
            self, service, path, interface, method, signature, args, ok, error, timeout
        ):
            if path == "/Dc/Battery/Soc":
                ok(87.5)
            else:
                raise RuntimeError("transport closed")

    reader = gx.VictronReader(LostBus(), lambda: 10)
    reader.snapshot = (9, {"Hub": 4, "Voltage": 52})
    done = []
    reader.poll(lambda: done.append(reader.snapshot))
    assert done == [None]


def test_idle_and_unknown_hub_mode_withdraw_a_previous_limit():
    model, live = ready()
    assert live["Limit"] is not None
    idle = step(model, 112, generation=0, fault="idle")
    assert idle["Limit"] is None and idle["State"] == "idle"
    unknown = step(model, 118, gx_sample(Hub4Mode=7))
    assert unknown["Limit"] is None and unknown["State"] == "ess-unavailable"


def test_later_changes_to_a_caller_owned_pair_cannot_change_the_limit():
    model, live = ready()
    pair = {
        "State": "active",
        "Generation": 12000,
        "GridPower": 0,
        "L1/GridPower": 0,
        "L2/GridPower": 0,
        "L3/GridPower": 0,
    }
    model.observe(112, {"/Ac/Power": 12000, "/Ac/MaxPower": 30000}, None, pair)
    pair["GridPower"] = -9000
    assert model.evaluate(112, (112, gx_sample()), 1)["Limit"] == live["Limit"]


@pytest.mark.parametrize(
    "key",
    [
        "BmsControl",
        "VebusConnected",
        "BatteryConnected",
        "Source",
        "ActiveInput",
        "Mppt1/Connected",
        "Hub4Mode",
    ],
)
def test_boolean_is_not_a_gx_source_status_or_mode(key):
    model, _ = ready()
    row = step(model, 112, gx_sample(**{key: True}))
    assert row["Limit"] is None


def test_reader_freezes_numeric_values_including_invalid_extremes():
    bus = FakeBus()
    reader = gx.VictronReader(bus, lambda: 10)
    reader.poll(lambda: None)
    bus.respond([])
    with pytest.raises(TypeError):
        reader.snapshot[1]["Source"] = 2


def test_invalid_pair_cannot_feed_the_grid_estimate():
    model, _ = ready()
    pair = {"State": "active", "GridPower": True, "Generation": 12000}
    model.observe(112, {"/Ac/Power": 12000, "/Ac/MaxPower": 30000}, None, pair)
    assert model.evaluate(112, (112, gx_sample()), 1)["Limit"] is None


def test_inclusive_sample_and_skew_boundaries_and_reduction():
    model, row = ready(Hub4Mode=2)
    assert row["Reduction"] == 3050
    row = model.evaluate(118, (113, gx_sample(Hub4Mode=2)), 1)
    assert row["Watchdog"] == "healthy" and row["MeterState"] == "active"
    assert row["SampleAge"] == 12 and row["Mode"] == "grid"
    assert model.evaluate(118.001, (118, gx_sample()), 1)["Watchdog"] == "timeout"
    model, _ = ready()
    assert model.evaluate(109, (109, gx_sample(GridSetpoint=80)), 1)["Limit"] == 11920
    observe(model, 118)
    assert model.evaluate(118, (115, gx_sample()), 1)["Limit"] == 11920
    assert model.evaluate(118, (112, gx_sample()), 1)["Limit"] is None


def test_island_age_and_no_grid_backfeed_value():
    island = dict(Source=240, ActiveInput=240)
    model, _ = ready(**island)
    row = model.evaluate(108, (108, gx_sample(**island)), 1)
    assert row["SampleAge"] == 2 and row["Backfeed"] is None
    assert row["Reduction"] == 0


def test_bms_and_solar_at_physical_boundaries():
    _, row = ready(
        Soc=0, VebusChargeCurrentLimit=300, **{"Mppt1/Current": 0, "Mppt1/Instance": 0}
    )
    assert row["State"] == "grid" and row["ChargeBudget"] == 14000
    row = step(VictronShadow(), 100, gx_sample(**{"Mppt1/Voltage": 0}))
    assert row["State"] == "gx-unavailable"
    assert row["Limit"] is None
    _, row = ready(ChargeCurrentLimit=0)
    assert row["Reason"] == "no-charge-headroom"
    _, row = ready(Soc=100)
    assert row["Reason"] == "battery-full"


def test_gx_poll_deadline_and_invalidated_snapshot_while_replacing_a_batch():
    bus = FakeBus()
    now = 10
    reader = gx.VictronReader(bus, lambda: now)
    reader.poll(lambda: None)
    assert bus.calls[0][2] == "ListNames" and bus.calls[1][2] == "GetValue"
    now = 12
    bus.respond([])
    assert reader.snapshot[0] == 10
    reader.poll(lambda: None)
    assert reader.snapshot[0] == 10
    now = 13
    reader.poll(lambda: None)
    assert len(bus.pending) == 3
    now = 14
    invalidations = []
    reader.poll(lambda: invalidations.append(reader.snapshot))
    assert reader.snapshot is None
    assert invalidations == [None]


@pytest.mark.parametrize("offset,reason", [(2, "waiting-for-gx"), (0, None)])
def test_meter_offset_is_applied_in_the_direction_of_later_completion(offset, reason):
    model, _ = ready()
    pair = {
        "State": "active",
        "Generation": 12000,
        "GridPower": 0,
        "L1/GridPower": 0,
        "L2/GridPower": 0,
        "L3/GridPower": 0,
        "PvStartTimestamp": 1000,
        "MeterTimestamp": 1000 + offset,
    }
    model.observe(112, {"/Ac/Power": 12000, "/Ac/MaxPower": 30000}, None, pair)
    row = model.evaluate(114, (110, gx_sample()), 1)
    if reason:
        assert row["Reason"] == reason and row["Limit"] is None
    else:
        assert row["Limit"] == 11950


def test_skewed_meter_with_simultaneous_gx_and_pv_cannot_confirm_an_old_limit():
    model, _ = ready()
    pair = {
        "State": "active",
        "Generation": 12000,
        "GridPower": 0,
        "L1/GridPower": 0,
        "L2/GridPower": 0,
        "L3/GridPower": 0,
        "PvStartTimestamp": 1000,
        "MeterTimestamp": 1004,
    }
    model.observe(112, {"/Ac/Power": 12000, "/Ac/MaxPower": 30000}, None, pair)
    row = model.evaluate(116, (112, gx_sample()), 1)
    assert row["Limit"] is None and row["Reason"] == "unsynchronized"


@pytest.mark.parametrize(
    "watts,rating",
    [
        (True, 30000),
        (100, False),
        (30001, 30000),
        (None, None),
        (-1, 30000),
        (0, 0),
        (1, 1.5),
    ],
)
def test_bad_observation_clears_previous_hold_even_if_caller_missed_the_fault(
    watts, rating
):
    model, _ = ready()
    model.observe(112, {"/Ac/Power": watts, "/Ac/MaxPower": rating}, None, None)
    row = model.evaluate(112, (112, gx_sample()), 1)
    assert row["State"] == "inverter-lost" and row["Limit"] is None


def test_valid_zero_under_curtailment_is_distinct_from_an_idle_inverter():
    model, _ = ready()
    row = step(model, 112, generation=0)
    assert row["State"] == "grid" and row["Limit"] == 0
    row = step(model, 118, generation=0, fault="idle")
    assert row["State"] == "idle" and row["Limit"] is None


def test_meter_only_expiry_does_not_cancel_island_or_generator_policies():
    island = dict(Source=240, ActiveInput=240)
    model, row = ready(**island)
    model.expire(False)
    assert model.evaluate(107, (107, gx_sample(**island)), 1)["Limit"] == row["Limit"]
    assert (
        model.evaluate(107, (107, gx_sample(Source=2, ActiveInput=0)), 1)["Limit"] == 0
    )
    model.expire(True)
    assert model.evaluate(107, (107, gx_sample(**island)), 1)["Limit"] is None


def test_typed_grid_decision_does_not_depend_on_mutable_dbus_rows():
    from dataclasses import FrozenInstanceError
    from dbus_huaweisun2000_pvinverter.samples import (
        GridPair,
        GridSnapshot,
        BatterySnapshot,
        PowerLimitDecision,
    )
    from dbus_huaweisun2000_pvinverter.shadow_targets import (
        battery_snapshot,
        grid_snapshot,
        grid_target,
    )

    row = gx_sample()
    row["EssMode"] = "optimized"
    row["Hub4Mode"] = 2
    pair = GridPair.parse(
        dict(
            State="active",
            Generation=12000,
            GridPower=0,
            **{"L1/GridPower": -1000, "L2/GridPower": 0, "L3/GridPower": 1000},
        )
    )
    battery = battery_snapshot(row)
    assert isinstance(battery, BatterySnapshot)
    assert battery.remaining() == 13000 and battery.solar_w == 3000
    grid = grid_snapshot(row, pair, battery)
    assert isinstance(grid, GridSnapshot)
    row.update(GridSetpoint=6000, Voltage=1, BatteryPower=15000)
    assert grid_target(grid).watts == 8950
    with pytest.raises(FrozenInstanceError):
        grid.setpoint_w = 42
    model, result = ready()
    assert isinstance(model._decision, PowerLimitDecision)
    assert result["Limit"] == model._decision.limit_w


@pytest.mark.parametrize("key", ["GridSetpoint", "BatteryPower"])
@pytest.mark.parametrize("invalid", [True, float("nan"), float("inf"), "1"])
def test_malformed_grid_inputs_never_reach_target_calculation(key, invalid):
    row = step(VictronShadow(), 100, gx_sample(**{key: invalid}))
    assert row["Reason"] == "invalid-grid-or-battery-power" and row["Limit"] is None


class SwitchingBus:
    """Two battery services remain online while the selected one changes."""

    def __init__(self):
        self.names = [
            gx.PREFIX + suffix
            for suffix in (
                "system",
                "settings",
                "battery.a",
                "battery.b",
                "vebus.a",
                "vebus.b",
                "solarcharger.a",
                "solarcharger.b",
            )
        ]
        self.owners = {n: f":1.{i}" for i, n in enumerate(self.names)}
        self.battery, self.vebus = self.names[2], self.names[4]
        self.pending = []
        self.reads = []

    def call_async(
        self, service, path, interface, method, signature, args, ok, error, timeout
    ):
        self.pending.append((service, path, method, args, ok, error))

    def answer(self, service, path, method, args):
        if method == "ListNames":
            return list(self.names)
        if method == "GetNameOwner":
            return self.owners.get(args[0])
        assert method == "GetValue"
        if path == "/ActiveBmsService":
            return self.battery
        if path == "/VebusService":
            return self.vebus
        self.reads.append(service)
        owner = {v: k for k, v in self.owners.items()}.get(service, service)
        if owner not in self.names:
            return None  # The pinned connection vanished during verification.
        index = self.names.index(owner)
        group = (
            gx.SYSTEM,
            gx.SETTINGS,
            gx.BATTERY,
            gx.BATTERY,
            gx.VEBUS,
            gx.VEBUS,
            gx.MPPT,
            gx.MPPT,
        )[index]
        if path not in group.values():
            tree = {
                leaf[len(path) + 1 :]: self.answer(service, leaf, method, args)
                for leaf in group.values()
                if leaf.startswith(path + "/")
            }
            assert tree
            return tree
        key = next(k for k, p in group.items() if p == path)
        if index >= 6:
            key = f"Mppt{index-5}/" + key
        if index == 3 and key == "ChargeCurrentLimit":
            return 0
        return gx_sample()[key]

    def respond(self, change=None):
        changed = False
        while self.pending:
            service, path, method, args, ok, error = self.pending.pop(0)
            value = self.answer(service, path, method, args)
            if change and path == "/Info/MaxChargeCurrent" and not changed:
                change()
                changed = True
            if value is None:
                error(RuntimeError("gone"))
            else:
                ok(value)
            ok(777)
        assert changed or not change


@pytest.mark.parametrize("fault", ["bms", "vebus", "owner", "missing", "mppt"])
def test_reject_mixed_gx_batch_and_requalify_after_transfer(fault):
    bus = SwitchingBus()
    now = 100
    reader = gx.VictronReader(bus, lambda: now)
    model = VictronShadow()
    results = []

    def transfer():
        if fault == "bms":
            bus.battery = bus.names[3]
        elif fault == "vebus":
            bus.vebus = bus.names[5]
        elif fault == "owner":
            bus.owners[bus.battery] = ":1.50"
        elif fault == "missing":
            del bus.owners[bus.battery]
        else:
            bus.names.append(gx.PREFIX + "solarcharger.c")

    def cycle(t, during=None):
        nonlocal now
        now = t
        observe(model, t)
        reader.poll(lambda: results.append(model.evaluate(t, reader.snapshot, 2)))
        bus.respond(during)
        return results[-1]

    assert cycle(100)["Limit"] is None
    assert cycle(106)["Limit"] == 11950
    rejected = cycle(112, transfer)
    assert rejected["Limit"] is rejected["ChargeBudget"] is None
    assert reader.snapshot is None
    if fault == "missing":
        bus.owners[bus.battery] = ":1.51"
    if fault == "mppt":
        bus.names.pop()
    assert cycle(118)["Limit"] is None
    assert cycle(124)["Limit"] == (8950 if fault == "bms" else 11950)
    assert len(results) == 5
    assert all(n.startswith(":") for n in bus.reads)


def test_owner_changed_between_polls_does_not_inherit_previous_decision():
    bus = SwitchingBus()
    reader = gx.VictronReader(bus, lambda: 8)
    events = []
    for owner in (":1.20", ":1.25", ":1.25"):
        bus.owners[bus.vebus] = owner
        reader.poll(lambda: events.append(reader.snapshot is not None))
        bus.respond()
    assert events == [True, False, True]


def test_alias_is_not_a_unique_dbus_owner():
    bus = SwitchingBus()
    bus.owners[bus.battery] = bus.battery
    reader = gx.VictronReader(bus, lambda: 10)
    reader.poll(lambda: None)
    bus.respond()
    assert reader.snapshot is None
    assert not bus.reads


class ChangingControls(SwitchingBus):
    """Same D-Bus names and owners, new values after a reply was sampled."""

    def __init__(self):
        super().__init__()
        self.values = {}
        self.change = None

    def answer(self, service, path, method, args):
        value = super().answer(service, path, method, args)
        key = (service, path)
        old = self.values.get(key, value)
        if self.change and self.change[:2] == key:
            self.values[key] = self.change[2]
            self.change = None
        return old


@pytest.mark.parametrize("island", [False, True])
def test_same_bms_revokes_charging_during_poll_and_requires_new_pairs(island):
    bus = ChangingControls()
    model = VictronShadow()
    now = 100
    reader = gx.VictronReader(bus, lambda: now)
    if island:
        bus.values[":1.0", "/Ac/ActiveIn/Source"] = 240
        bus.values[":1.4", "/Ac/ActiveIn/ActiveInput"] = 240

    def cycle(stamp, fresh=True):
        nonlocal now
        now = stamp
        if fresh:
            observe(model, stamp)
        reader.poll(lambda: None)
        bus.respond()
        return model.evaluate(now, reader.snapshot, 1 if island else 2)

    assert cycle(100)["Limit"] is None
    assert cycle(106)["Limit"] == (16000 if island else 11950)
    bus.change = (":1.2", "/Info/MaxChargeCurrent", 0)
    rejected = cycle(112)
    assert rejected["Limit"] is rejected["ChargeBudget"] is None
    assert rejected["State"] == "gx-unavailable"
    assert cycle(114, False)["Limit"] is None
    assert cycle(118)["Limit"] is None
    latest = cycle(124)
    assert latest["ChargeBudget"] == 0
    assert latest["Limit"] == (3000 if island else 8950)


@pytest.mark.parametrize(
    "owner,path,value",
    [
        (0, "/Control/BmsParameters", 0),
        (0, "/Dc/Battery/Soc", 100),
        (0, "/Ac/ActiveIn/Source", 240),
        (0, "/DynamicEss/ErrorCode", 1),
        (1, "/Settings/CGwacs/Hub4Mode", 3),
        (2, "/Connected", 0),
        (2, "/Info/MaxChargeCurrent", None),
        (2, "/Info/MaxChargeCurrent", 100),
        (4, "/Connected", True),
        (4, "/BatteryOperationalLimits/MaxChargeCurrent", 0),
        (4, "/Ac/ActiveIn/ActiveInput", 0),
        (6, "/Connected", 0),
        (7, "/DeviceInstance", 279),
    ],
)
def test_changed_or_lost_control_reply_rejects_batch(owner, path, value):
    bus = ChangingControls()
    reader = gx.VictronReader(bus, lambda: 6)
    bus.change = (f":1.{owner}", path, value)
    results = []
    reader.poll(lambda: results.append(reader.snapshot))
    bus.respond()
    assert bus.change is None
    assert results == [None]


class SignallingBus(ChangingControls):
    def __init__(self):
        super().__init__()
        self.listeners = []

    def add_signal_receiver(self, callback, **options):
        entry = (callback, options)
        self.listeners.append(entry)
        return SimpleNamespace(remove=lambda: self.listeners.remove(entry))

    def signal(self, owner, path, value, grouped):
        member = "ItemsChanged" if grouped else "PropertiesChanged"
        payload = {"Value": value}
        for callback, match in self.listeners:
            if match["signal_name"] != member:
                continue
            if match["path"] != ("/" if grouped else path):
                continue
            callback(
                {path: payload} if grouped else payload,
                **{match["sender_keyword"]: owner},
            )


@pytest.mark.parametrize("grouped", [True, False])
@pytest.mark.parametrize(
    "owner,path,amps",
    [
        (":1.2", "/Info/MaxChargeCurrent", 320),
        (":1.4", "/BatteryOperationalLimits/MaxChargeCurrent", 260),
    ],
)
def test_charge_signal_clears_hold_even_if_restored_before_final_check(
    grouped, owner, path, amps
):
    bus = SignallingBus()
    reader = gx.VictronReader(bus, lambda: 10)
    events = []

    def publish():
        events.append(reader.snapshot is not None)

    reader.poll(publish)
    bus.respond()
    bus.signal(":1.3", path, 0, grouped)
    bus.signal(owner, path, amps, grouped)
    bus.signal(owner, "/Some/Other/Path", 0, grouped)
    assert events == [True]

    def transient():
        bus.signal(owner, path, 0, grouped)
        assert reader.snapshot is None
        bus.signal(owner, path, amps, grouped)

    reader.poll(publish)
    bus.respond(transient)
    assert events == [True, False]
    reader.poll(publish)
    bus.respond()
    bus.signal(owner, path, [], grouped)
    assert events == [True, False, True, False]


def test_inaccessible_gx_signals_still_require_a_second_read():
    bus = ChangingControls()

    def unavailable(*args, **kwargs):
        raise RuntimeError("subscription denied")

    bus.add_signal_receiver = unavailable
    reader = gx.VictronReader(bus, lambda: 10)
    bus.change = (":1.2", "/Info/MaxChargeCurrent", 0)
    reader.poll(lambda: None)
    bus.respond()
    assert reader.snapshot is None
    reader.poll(lambda: None)
    bus.respond()
    assert reader.snapshot.values["ChargeCurrentLimit"] == 0
