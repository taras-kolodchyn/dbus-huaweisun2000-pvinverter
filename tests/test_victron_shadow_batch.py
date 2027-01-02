"""Compare the actual reader on scalar and grouped read-only GX services."""

from collections import Counter
import pytest

from test_victron_shadow import SignallingBus, gx, gx_sample


class Unsupported(Exception):
    def get_dbus_name(self):
        return "org.freedesktop.DBus.Error.UnknownMethod"


class RecordingBus(SignallingBus):
    def __init__(self):
        super().__init__()
        self.calls = Counter()

    def call_async(
        self, service, path, interface, method, signature, args, ok, error, timeout
    ):
        self.calls[service, path, method] += 1
        assert method in ("GetNameOwner", "ListNames", "GetValue")
        assert timeout == 0.8 and path != "/"
        super().call_async(
            service, path, interface, method, signature, args, ok, error, timeout
        )


def poll(reader):
    results = []
    reader.bus.calls.clear()
    reader.poll(lambda: results.append(reader.snapshot))
    reader.bus.respond()
    assert len(results) == 1
    return results[0]


@pytest.mark.parametrize("island", [False, True])
def test_grouped_reads_preserve_both_passes_and_the_same_fields(island):
    bus = RecordingBus()
    if island:
        bus.values[":1.0", "/Ac/ActiveIn/Source"] = 240
        bus.values[":1.4", "/Ac/ActiveIn/ActiveInput"] = 240
    scalar = poll(gx.VictronReader(bus, lambda: 100, grouped=False))
    assert bus.calls.total() == 74
    assert scalar.values == (
        gx_sample(Source=240, ActiveInput=240) if island else gx_sample()
    )
    reader = gx.VictronReader(bus, lambda: 100)
    for _ in range(3):
        assert poll(reader) == scalar
        assert bus.calls.total() <= 55
        assert sum(n for (_, _, m), n in bus.calls.items() if m == "GetNameOwner") == 12
        for service, path in [
            (":1.1", "/Settings/CGwacs"),
            (":1.1", "/Settings/SystemSetup"),
            (":1.0", "/DynamicEss"),
            (":1.4", "/Ac"),
            (":1.2", "/Info/MaxChargeCurrent"),
        ]:
            assert bus.calls[service, path, "GetValue"] == 2
        assert bus.calls[":1.0", "/Dc/Battery/Soc", "GetValue"] == 1


def intercept(bus, reader, path, action):
    results = []
    reader.poll(lambda: results.append(reader.snapshot))
    while bus.pending:
        service, target, method, args, ok, error = bus.pending.pop(0)
        if target == path:
            action(ok, error)
            return results, ok, error
        ok(bus.answer(service, target, method, args))
    pytest.fail("expected a grouped request")


def test_unknown_tree_falls_back_on_same_owner_and_probes_replacement():
    bus = RecordingBus()
    reader = gx.VictronReader(bus, lambda: 100)
    path = "/Settings/CGwacs"
    results, late, _ = intercept(bus, reader, path, lambda ok, err: err(Unsupported()))
    late({})
    bus.respond()
    assert len(results) == 1 and results[0].values == gx_sample()
    assert bus.calls[":1.1", path, "GetValue"] == 1
    assert bus.calls[":1.1", path + "/Hub4Mode", "GetValue"] == 2
    assert poll(reader).values == gx_sample()
    assert bus.calls[":1.1", path, "GetValue"] == 0
    bus.owners[bus.names[1]] = ":1.48"
    assert poll(reader) is None
    assert bus.calls[":1.48", path, "GetValue"] == 2
    assert poll(reader).values == gx_sample()


@pytest.mark.parametrize("fault", [None, 1, [], {"Soc": 100}, TimeoutError()])
def test_incomplete_or_timed_out_group_never_confirms_a_limit(fault):
    bus = RecordingBus()
    reader = gx.VictronReader(bus, lambda: 100)
    assert poll(reader)
    results, late, fail = intercept(
        bus,
        reader,
        "/Dc/Battery",
        lambda ok, err: err(fault) if isinstance(fault, Exception) else ok(fault),
    )
    bus.respond()
    late({"Power": 10, "Voltage": 50, "Soc": 89})
    fail(Unsupported())
    assert results == [None]
    assert poll(reader).values == gx_sample()
    assert bus.calls[":1.0", "/Dc/Battery", "GetValue"] == int(
        isinstance(fault, Exception)
    )


def test_revoked_group_cannot_submit_fallback_reads_or_change_capabilities():
    bus = RecordingBus()
    reader = gx.VictronReader(bus, lambda: 100)
    assert poll(reader)
    results, late, fail = intercept(bus, reader, "/Dc/Battery", lambda *_: None)
    bus.signal(":1.0", "/Dc/Battery/Soc", 100, False)
    calls = bus.calls.copy()
    fail(Unsupported())
    late({})
    bus.respond()
    assert results == [None] and bus.calls == calls
    assert poll(reader).values == gx_sample()
    assert bus.calls[":1.0", "/Dc/Battery", "GetValue"] == 1


def test_large_tree_reverts_to_scalars_only_when_the_pass_is_sparse():
    class Wide(RecordingBus):
        def answer(self, service, path, method, args):
            value = super().answer(service, path, method, args)
            if path == "/Ac":
                value.update({f"Unused{i}": i for i in range(8)})
            return value

    bus = Wide()
    reader = gx.VictronReader(bus, lambda: 42)
    for _ in range(2):
        assert poll(reader).values == gx_sample()
        # 16 items in one reply for 8 paths. The second pass needs only two.
        assert bus.calls[":1.4", "/Ac", "GetValue"] == 1
        assert bus.calls[":1.4", "/Ac/NumberOfPhases", "GetValue"] == 1
        assert bus.calls[":1.4", "/Ac/ActiveIn/ActiveInput", "GetValue"] == 1


def test_synchronous_tree_failure_revokes_without_dispatching_more_requests():
    class Lost(RecordingBus):
        def call_async(self, *args, **kwargs):
            if args[1] == "/Dc/Battery":
                raise ConnectionError("lost bus")
            return super().call_async(*args, **kwargs)

    bus = Lost()
    assert poll(gx.VictronReader(bus)) is None
    assert bus.calls.total() == 9


def test_boundary_without_signal_must_requalify_on_leaving_full():
    bus = RecordingBus()
    reader = gx.VictronReader(bus)
    key = ":1.0", "/Dc/Battery/Soc"
    bus.values[key] = 100
    assert poll(reader).values["Soc"] == 100
    bus.values[key] = 99.9
    assert poll(reader) is None
    assert poll(reader).values["Soc"] == 99.9
