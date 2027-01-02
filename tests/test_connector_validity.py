"""Follow malformed FC03 measurements all the way to the published PV service."""

import struct

import pytest

from driver_lab.measurements import FakeSun2000, build_values
from driver_lab.service import FakeDBus, FakeSettingsForService, SpyTimeout, m
from test_connector_session import R, Swappable, cm


class PowerDongle(Swappable):
    ac = 1800
    dc = 1900
    energy = 150

    def read_range(self, start, **kwargs):
        if start == 37100:
            payload = bytearray(78)
            payload[1] = payload[51] = payload[77] = 1
            return bytes(payload)
        if start == 32106:
            return struct.pack(">I", self.energy)
        data = bytearray(super().read_range(start, **kwargs))
        if start in (32016, 32064):
            for address, watts in ((32064, self.dc), (32080, self.ac)):
                struct.pack_into(">i", data, (address - start) * 2, watts)
        return bytes(data)


def monitoring(device):
    connector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: device, time_fn=lambda: device.now
    )
    assert connector.getStaticData()["SN"] == "A01"
    settings = FakeSettingsForService()
    settings.values.update(smart_meter=1, shadow_mode=1)
    timer = SpyTimeout()
    service = m.DbusSun2000Service(
        "test.service",
        settings,
        m._build_dbus_paths(),
        connector,
        service_factory=FakeDBus,
        timeout_add=timer.add,
    )
    return service, connector, service._dbusservice.paths, timer


@pytest.mark.parametrize("field", ["ac", "dc"])
def test_reserved_signed_power_is_not_a_success_or_a_disconnect(field):
    dev = PowerDongle()
    service, connector, paths, timer = monitoring(dev)
    service._update()
    assert paths["/Ac/Power"] == 1800
    assert paths["/Diagnostics/Shadow/Total/Limit"] == 1800
    stamp = paths["/Diagnostics/LastUpdateTimestamp"]
    dev.energy = 300
    for count, raw in enumerate((2**31 - 1, -(2**31), 2**31 - 1), 1):
        dev.now += 11
        setattr(dev, field, raw)
        service._update()
        assert not connector.power_sample_valid
        for path in (
            "/Ac/Power",
            "/Dc/Power",
            "/Yield/Power",
            "/Ac/L1/Power",
            "/Diagnostics/Shadow/Total/Limit",
        ):
            assert paths[path] is None, path
        assert paths["/Connected"] == 1
        assert paths["/Diagnostics/Shadow/State"] == "invalid-power"
        assert paths["/Diagnostics/InvalidSampleCount"] == count
        assert paths["/Diagnostics/SuccessCount"] == paths["/UpdateIndex"] == 1
        assert paths["/Diagnostics/FailureCount"] == 0
        assert paths["/Diagnostics/LastUpdateTimestamp"] == stamp
        assert paths["/Ac/Energy/Forward"] == 1.5
        assert timer.ms == 1000
        assert "/Ac/PowerLimit" not in paths
    assert dev.ratings == 1
    dev.ac = dev.dc = 0
    dev.now += 11
    service._update()
    assert connector.power_sample_valid
    assert paths["/Ac/Power"] == 0
    assert paths["/Ac/Energy/Forward"] == 3
    assert paths["/Diagnostics/SuccessCount"] == 2
    dev.down = True
    service._update()
    assert paths["/Connected"] == 0
    assert paths["/Diagnostics/FailureCount"] == 1
    assert paths["/Diagnostics/InvalidSampleCount"] == 3


@pytest.mark.parametrize("power", [-1, 0, 30001, 2**31 - 2, -(2**31) + 1])
def test_signed_values_are_preserved_but_shadow_has_its_own_domain(power):
    dev = PowerDongle()
    service, connector, paths, _ = monitoring(dev)
    dev.ac = power
    service._update()
    assert connector.power_sample_valid
    assert paths["/Ac/Power"] == power
    assert paths["/Diagnostics/Shadow/State"] == (
        "idle" if not power else "invalid-power"
    )
    assert paths["/Diagnostics/Shadow/Total/Limit"] is None


@pytest.mark.parametrize(
    "register,invalid,paths",
    [
        (
            R.PhaseACurrent,
            -2147483.648,
            ("/Ac/L1/Current", "/Ac/L1/Power", "/Ac/Current"),
        ),
        (R.PhaseBVoltage, 6553.5, ("/Ac/L2/Voltage", "/Ac/L2/Power")),
        (R.PowerFactor, 32.767, ("/Ac/L1/Power", "/Ac/L2/Power")),
        (R.GridFrequency, 655.35, ("/Ac/L1/Frequency",)),
        (
            R.AccumulatedEnergyYield,
            42949672.95,
            ("/Ac/Energy/Forward", "/Ac/L2/Energy/Forward"),
        ),
        (R.PV1Voltage, 3276.7, ("/Pv/V", "/Pv/I")),
    ],
)
def test_single_reads_validate_scaled_fields_before_computing_dependents(
    register, invalid, paths
):
    values = {**build_values(), register: invalid}
    device = FakeSun2000(values=values)
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: device)
    data = collector.getData()
    for path in paths:
        assert data[path] is None, path
    assert data["/Ac/Power"] == 9000


def test_safe_float_compatibility_cannot_convert_invalid_data_to_a_measurement():
    for invalid in (None, True, "invalid", float("nan")):
        assert cm.safe_float(invalid, None) is None


@pytest.mark.parametrize("factor", [-1.001, 1.001])
def test_invalid_power_factor_leaves_all_phase_powers_unknown(factor):
    device = FakeSun2000(values={**build_values(), R.PowerFactor: factor})
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: device)
    data = collector.getData()
    assert data["/Ac/Power"] == 9000
    assert all(data[f"/Ac/L{i}/Power"] is None for i in range(1, 4))
