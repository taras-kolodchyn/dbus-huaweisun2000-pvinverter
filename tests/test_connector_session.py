"""Read-only device swaps and transport failures, no real Modbus connection."""

import struct
import pytest
from driver_lab.measurements import DiagnosticDongle, cm, registers

R = registers.InverterEquipmentRegister


class Swappable(DiagnosticDongle):
    def __init__(self):
        super().__init__(
            values={
                R.SN: "A01",
                R.Model: "SUN2000-30KTL-M3",
                R.FirmwareVersion: "v1",
                R.MaximumActivePower: 30000,
            }
        )
        self.socket = object()
        self.unit = 7
        self.host = "192.0.2.1"
        self.now = 0
        self.down = False
        self.failed_rating = False
        self.replace_during = None
        self.ratings = 0

    @property
    def connection_key(self):
        return self.host, 502, self.unit, self.socket

    def connect(self):
        return not self.down

    def read(self, reg, **kw):
        if self.replace_during == reg:
            self.socket = object()
        if reg == R.MaximumActivePower and self.failed_rating:
            raise TimeoutError()
        return super().read(reg, **kw)

    def read_range(self, start, **kw):
        if self.replace_during == start:
            self.socket = object()
        if start == 30075:
            self.ratings += 1
            if self.failed_rating:
                raise TimeoutError()
            return struct.pack(">I", self.values[R.MaximumActivePower])
        return super().read_range(start, **kw)


def live():
    dev = Swappable()
    c = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: dev, time_fn=lambda: dev.now
    )
    assert c.getStaticData()["SN"] == "A01"
    assert c.getData()["/Ac/MaxPower"] == 30000
    dev.read_calls.clear()
    dev.now = 5
    return c, dev


@pytest.mark.parametrize(
    "reg,bad",
    [
        (R.SN, "B01"),
        (R.SN, ""),
        (R.Model, "SUN2000-10KTL-M1"),
        (R.FirmwareVersion, "v2"),
        (R.MaximumActivePower, 10000),
        (R.MaximumActivePower, 0),
    ],
)
def test_new_session_cannot_publish_another_devices_data(reg, bad):
    c, dev = live()
    dev.down = True
    assert c.getData() is None
    dev.down = False
    dev.socket = object()
    orig = dev.values[reg]
    dev.values[reg] = bad
    assert c.getData() is None
    assert c.getData() is None
    assert not c.power_sample_valid and c.diagnostic_sample is None
    dev.values[reg] = orig
    dev.socket = object()
    assert c.getData()["/Ac/MaxPower"] == 30000
    assert c.power_sample_valid


@pytest.mark.parametrize("field,new", [("unit", 8), ("host", "192.0.2.2")])
def test_unit_or_host_switch_invalidates_live_binding(field, new):
    c, dev = live()
    setattr(dev, field, new)
    assert c.getData() is None
    assert not c.power_sample_valid


def test_same_inverter_new_socket_revalidates_only_once():
    c, dev = live()
    assert c.getData() and dev.ratings == 1
    assert R.SN not in dev.read_calls
    dev.socket = object()
    assert c.getData() and c.getData()
    assert dev.read_calls.count(R.SN) == 1
    assert dev.ratings == 2


def test_failed_rating_refresh_never_reuses_expired_limit():
    c, dev = live()
    dev.now = 3599.9
    dev.failed_rating = True
    assert c.getData() and c.power_sample_valid
    for dev.now in (3600, 7200):
        assert c.getData() is None
        assert not c.power_sample_valid
    dev.failed_rating = False
    assert c.getData()["/Ac/MaxPower"] == 30000


def test_retry_crossing_socket_boundary_discards_entire_poll():
    c, dev = live()
    dev.replace_during = 32016
    assert c.getData() is None
    assert not c.power_sample_valid
    dev.replace_during = None
    assert c.getData() and dev.ratings == 2


def test_discovery_cannot_assemble_identity_from_two_sessions():
    c, dev = live()
    dev.replace_during = R.SN
    assert c.getStaticData() is None


@pytest.mark.parametrize("address", [37100, 40125])
def test_meter_and_probe_ignore_reply_from_changed_socket(address):
    c, dev = live()
    dev.replace_during = address
    # The same entry point is passed to both read-only diagnostics.
    reader = getattr(c, "read_diagnostic", dev.read_range)
    with pytest.raises(ConnectionError):
        reader(address, quantity=1, retries=1, retry_delay=0)
    with pytest.raises(ConnectionError):
        reader(address, quantity=1, retries=1, retry_delay=0)


def test_failed_identity_read_stays_offline_until_rechecked(monkeypatch):
    c, dev = live()
    original = dev.read
    dev.socket = object()

    def fail(reg, **kw):
        raise TimeoutError()

    monkeypatch.setattr(dev, "read", fail)
    assert c.getData() is None
    monkeypatch.setattr(dev, "read", original)
    assert c.getData() and c.power_sample_valid


def test_monitor_does_not_publish_under_missing_identity():
    c, dev = live()
    dev.values[R.SN] = "unknown"
    c.getStaticData()
    assert c.getData() is None


@pytest.mark.parametrize("rating", [0, -1, 2**31 - 1, 2**31, 1.5])
def test_invalid_first_rating_cannot_bind_a_device(rating):
    from dbus_huaweisun2000_pvinverter.device_identity import DeviceIdentity

    identity = DeviceIdentity(("lab.invalid", 502, 1), "A", "M3", "v1")
    with pytest.raises(ConnectionError):
        identity.check_rating(rating, True)
    with pytest.raises(ConnectionError):
        identity.check_rating(30000, False)
    identity.check_rating(30000, True)
    assert identity.rating == 30000


@pytest.mark.parametrize("unknown", [None, 1, False, " UNknown ", "X", "0", "none", ""])
def test_placeholder_is_not_an_identity(unknown):
    from dbus_huaweisun2000_pvinverter.device_identity import known

    assert not known(unknown, "M3") and not known("A01", unknown)
    assert known("A01", "M3")


def test_alarms_and_diagnostic_reads_use_only_the_current_session():
    c, dev = live()
    c.enable_diagnostics(alarms=True)
    assert c.getData()
    assert c.diagnostic_sample.alerts.fault == 2062
    assert c.read_diagnostic(
        32090, quantity=1, retries=1, retry_delay=0
    ) == struct.pack(">H", 2062)
    dev.fault = 2050
    dev.socket = object()
    dev.now += 1  # Well before the normal 60 s alarm refresh.
    assert c.getData()
    assert c.diagnostic_sample.alerts.fault == 2050
    assert dev.read_range_calls.count((32008, 32010)) == 2


def test_session_reopens_after_a_failed_check_even_if_transport_is_reused():
    c, dev = live()
    dev.down = True
    assert c.getData() is None
    dev.down = False
    dev.values[R.SN] = "B01"
    assert c.getData() is None
    assert dev.ratings == 1
    dev.values[R.SN] = "A01"
    assert c.getData() and c.session_restored
    assert dev.ratings == 2
    assert c.getData() and not c.session_restored


def test_recovery_identity_only_available_after_static_discovery():
    device = Swappable()
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: device)
    with pytest.raises(RuntimeError):
        _ = collector.identity
    collector.getStaticData()
    assert collector.identity.serial == "A01"
    assert collector.identity.rating is None
    collector.getData()
    assert collector.identity.rating == 30000


def test_supervised_identity_must_be_saved_before_accepting_a_rating(
    tmp_path, monkeypatch
):
    from dbus_huaweisun2000_pvinverter import recovery

    dev = Swappable()
    c = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: dev)
    c.getStaticData()
    monkeypatch.setattr(recovery, "STATE", tmp_path / "journal")
    guard = recovery.Recovery(c.identity)
    guard.save()
    c.on_verified_rating = guard.save
    original = recovery.history.replace_file
    calls = []

    def disk(path, data):
        calls.append(path)
        if len(calls) == 1:
            raise OSError("storage full")
        original(path, data)

    monkeypatch.setattr(recovery.history, "replace_file", disk)
    with pytest.raises(OSError):
        c.getData()
    assert not c.power_sample_valid
    assert recovery._load().expected.rating is None
    assert c.getData()["/Ac/MaxPower"] == 30000
    assert recovery._load().expected.rating == 30000
    assert c.getData() is not None
    assert calls == [recovery.STATE, recovery.STATE]
