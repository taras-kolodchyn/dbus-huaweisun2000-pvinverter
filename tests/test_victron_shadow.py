from pathlib import Path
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
        self.pending.append((service, path, ok, error))

    def respond(self, names):
        while self.pending:
            service, path, ok, error = self.pending.pop()
            values = {
                "/org/freedesktop/DBus": names,
                "/ActiveBmsService": gx.PREFIX + "battery.selected",
                "/VebusService": gx.PREFIX + "vebus.selected",
                "/Dc/Battery/Soc": [],
                "/Dc/Battery/Voltage": float("inf"),
            }
            if path == "/Hub":
                error(Exception())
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
        assert method in ("ListNames", "GetValue") and signature == "" and args == ()
        assert timeout < 1
    reader.poll(lambda: events.append(2))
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
    [(stamp, row)] = done
    assert stamp == 10 and row["Soc"] == 87.5
    assert row["Hub"] is None and row["Voltage"] is None


def test_idle_and_unknown_hub_mode_withdraw_a_previous_limit():
    model, live = ready()
    assert live["Limit"] is not None
    idle = step(model, 112, generation=0, fault="idle")
    assert idle["Limit"] is None and idle["State"] == "idle"
    unknown = step(model, 118, gx_sample(Hub4Mode=7))
    assert unknown["Limit"] is None and unknown["State"] == "ess-unavailable"
