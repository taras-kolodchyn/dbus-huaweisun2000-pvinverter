"""Connector blocks and data validity."""

import logging
import pytest
from driver_lab.measurements import (
    COMBINED_LIVE_RANGE_KEY,
    FakeSun2000,
    MAIN_RANGE_KEY,
    PV_INPUT_RANGE_KEY,
    _build_combined_live_range_payload,
    _build_main_range_payload,
    _build_pv_input_range_payload,
    _build_range_payload,
    _factory_with_values,
    build_values,
    cm,
    registers,
)


def test_get_data_prefers_batch_reads_for_contiguous_registers():
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class RangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = RangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Three-phase")

    data = collector.getData()

    assert data["/Ac/Power"] == 9000.0
    assert data["/StatusCode"] == 7
    assert data["/Diagnostics/DeviceStatus"] == 512
    assert data["status_message"] == "On-grid"
    assert data["/Dc/Power"] == 9500.0
    assert data["/Ac/MaxPower"] == 10000.0
    assert data["/Ac/Energy/Forward"] == 123.45
    assert data["/Ac/Energy/Today"] == 12340.0
    assert data["/Ac/L1/Frequency"] == 50.0
    assert data["/Pv/V"] == 500.0
    assert data["/Pv/I"] == 19.0
    assert data["/Yield/Power"] == 9500.0
    assert holder["instance"].read_calls == []
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]


@pytest.mark.parametrize(
    "state,expected",
    [
        (0x0000, 8),
        (0xA000, 8),
        (0x0100, 0),
        (0x0201, 7),
        (0x0202, 7),
        (0x0203, 7),
        (0x0300, 10),
        (0x0301, 8),
        (0x0303, 10),
        (0x0308, 8),
        (0x0501, 99),
        (0xFFFF, 99),
    ],
)
def test_device_status_from_single_register(state, expected):
    values = build_values()
    values[registers.InverterEquipmentRegister.DeviceStatus] = state
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=_factory_with_values(values)
    )
    data = collector.getData()
    assert data["/StatusCode"] == expected
    assert data["/Diagnostics/DeviceStatus"] == state
    assert data["status_message"] == (
        registers.InverterEquipmentRegister.DeviceStatus.value.mapping.get(
            state, "Unknown status 0xFFFF"
        )
    )


@pytest.mark.parametrize("status_supported", [False, True])
def test_rejected_status_block_preserves_power_and_probes_single_word(status_supported):
    values = build_values()

    class LegacyBlockSun2000(FakeSun2000):
        def read_range(self, start_address, end_address, **_kwargs):
            self.read_range_calls.append((start_address, end_address))
            if end_address == 32089:
                raise cm.inverter.UnsupportedRegisterError(
                    start_address, end_address - start_address + 1, "IllegalAddress"
                )
            return _build_range_payload(
                start_address,
                end_address,
                {
                    reg: val
                    for reg, val in self.values.items()
                    if start_address <= reg.value.address <= end_address
                },
            )

        def read(self, register, **kwargs):
            assert register == registers.InverterEquipmentRegister.DeviceStatus
            assert kwargs["retries"] == 1
            result = super().read(register)
            if not status_supported:
                raise cm.inverter.UnsupportedRegisterError(32089, 1, "IllegalAddress")
            return result

    inv = LegacyBlockSun2000(values=values)
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)
    first = collector.getData()
    values[registers.InverterEquipmentRegister.DeviceStatus] = 0x0300
    second = collector.getData()
    assert first["/Ac/Power"] == second["/Ac/Power"] == 9000.0
    assert inv.read_range_calls.count(MAIN_RANGE_KEY) == 1
    assert inv.read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == 1
    assert (32064, 32085) in inv.read_range_calls
    if status_supported:
        assert first["/StatusCode"] == 7 and second["/StatusCode"] == 10
        assert len(inv.read_calls) == 2
    else:
        assert first["/StatusCode"] == second["/StatusCode"] == 99
        assert second["/Diagnostics/DeviceStatus"] is None
        assert len(inv.read_calls) == 1


def test_get_data_falls_back_to_single_reads_when_batching_unavailable():
    values = build_values()

    class NoRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            raise RuntimeError("range reads unsupported")

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = NoRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    data = collector.getData()

    assert data["/Ac/Power"] == 9000.0
    assert data["/Ac/Energy/Today"] == 12340.0
    assert (
        registers.InverterEquipmentRegister.ActivePower in holder["instance"].read_calls
    )
    assert (
        registers.InverterEquipmentRegister.PowerFactor in holder["instance"].read_calls
    )


@pytest.mark.parametrize("permanent", [False, True])
def test_get_data_falls_back_to_separate_live_ranges_when_combined_read_fails(
    permanent,
):
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class CombinedReadFallbackSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) == COMBINED_LIVE_RANGE_KEY:
                if permanent:
                    raise cm.inverter.UnsupportedRegisterError(
                        start_address, end - start_address + 1, "IllegalAddress"
                    )
                raise RuntimeError("combined range temporarily unavailable")
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = CombinedReadFallbackSun2000(values=values)
        return holder["instance"]

    now = 0.0
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now,
    )
    collector.set_phase_type("Single-phase")

    data = collector.getData()

    assert data["/StatusCode"] == 7
    assert data["/Ac/Power"] == 9000.0
    assert data["/Pv/V"] == 500.0
    assert data["/Pv/I"] == 19.0
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        MAIN_RANGE_KEY,
        PV_INPUT_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]
    now = 60.0
    assert collector.getData()["/StatusCode"] == 7
    assert holder["instance"].read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == (
        1 if permanent else 2
    )
    assert holder["instance"].read_calls == []


def test_invalid_modbus_reply_aborts_live_cycle_without_single_reads():
    class InvalidReplySun2000(FakeSun2000):
        def read_range(self, start_address, **kwargs):
            raise cm.inverter.InvalidResponseError("stale response")

    inv = InvalidReplySun2000(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **kw: inv)
    with pytest.raises(cm.inverter.InvalidResponseError):
        collector.getData()
    assert inv.read_calls == []


def test_get_data_disables_unsupported_optional_daily_realtime_range(caplog):
    values = build_values()
    batch_payloads = {
        MAIN_RANGE_KEY: _build_main_range_payload(values),
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
    }

    class OptionalRealtimeUnsupportedSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) == (40562, 40563):
                raise cm.inverter.UnsupportedRegisterError(
                    start_address,
                    end - start_address + 1,
                    "IllegalAddress",
                )
            return batch_payloads[(start_address, end)]

        def read(self, register):
            if register == registers.InverterEquipmentRegister.DailyEnergyYieldRealtime:
                raise AssertionError(
                    "Collector should stop probing the unsupported realtime register"
                )
            return super().read(register)

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = OptionalRealtimeUnsupportedSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    with caplog.at_level(logging.INFO, logger=cm.LOG.name):
        first = collector.getData()
        second = collector.getData()

    assert first["/Ac/Energy/Today"] == 12340.0
    assert second["/Ac/Energy/Today"] == 12340.0
    assert holder["instance"].read_range_calls.count((40562, 40563)) == 1
    assert any(
        "Disabling optional Modbus range 40562-40563" in record.message
        for record in caplog.records
    )


def test_get_data_refreshes_main_power_range_every_cycle():
    first_values = build_values()
    second_values = build_values()
    first_energy_forward = first_values[
        registers.InverterEquipmentRegister.AccumulatedEnergyYield
    ]
    first_daily_energy = first_values[
        registers.InverterEquipmentRegister.DailyEnergyYield
    ]
    first_daily_energy_realtime = first_values[
        registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
    ]
    first_values[registers.InverterEquipmentRegister.ActivePower] = 900.0
    first_values[registers.InverterEquipmentRegister.InputPower] = 950.0
    second_values[registers.InverterEquipmentRegister.ActivePower] = 1200.0
    second_values[registers.InverterEquipmentRegister.InputPower] = 1300.0
    second_values[registers.InverterEquipmentRegister.DeviceStatus] = 0x0201

    auxiliary_payloads = {
        PV_INPUT_RANGE_KEY: _build_pv_input_range_payload(first_values),
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(first_values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: first_values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: (
                    first_energy_forward
                ),
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: (
                    first_daily_energy
                ),
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: (
                    first_daily_energy_realtime
                ),
            },
        ),
    }

    main_payloads = [
        _build_main_range_payload(first_values),
        _build_main_range_payload(second_values),
    ]
    combined_payloads = [
        _build_combined_live_range_payload(first_values),
        _build_combined_live_range_payload(second_values),
    ]

    class DynamicMainRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._main_reads = 0

        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            if (start_address, end) in (MAIN_RANGE_KEY, COMBINED_LIVE_RANGE_KEY):
                payloads = (
                    main_payloads
                    if (start_address, end) == MAIN_RANGE_KEY
                    else combined_payloads
                )
                payload = payloads[min(self._main_reads, len(payloads) - 1)]
                self._main_reads += 1
                return payload
            return auxiliary_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = DynamicMainRangeSun2000(values=first_values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 5.0
    second = collector.getData()

    assert first["/Ac/Power"] == 900.0
    assert first["/Dc/Power"] == 950.0
    assert second["/Ac/Power"] == 1200.0
    assert second["/Dc/Power"] == 1300.0
    assert first["/Diagnostics/DeviceStatus"] == 0x0200
    assert second["/Diagnostics/DeviceStatus"] == 0x0201
    assert second["status_message"] == "Grid connection: power limited"
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
    ]


def test_get_data_recovers_after_initial_connection_flap():
    values = build_values()
    batch_payloads = {
        COMBINED_LIVE_RANGE_KEY: _build_combined_live_range_payload(values),
        (30075, 30076): _build_range_payload(
            30075,
            30076,
            {
                registers.InverterEquipmentRegister.MaximumActivePower: values[
                    registers.InverterEquipmentRegister.MaximumActivePower
                ],
            },
        ),
        (32106, 32107): _build_range_payload(
            32106,
            32107,
            {
                registers.InverterEquipmentRegister.AccumulatedEnergyYield: values[
                    registers.InverterEquipmentRegister.AccumulatedEnergyYield
                ],
            },
        ),
        (32114, 32115): _build_range_payload(
            32114,
            32115,
            {
                registers.InverterEquipmentRegister.DailyEnergyYield: values[
                    registers.InverterEquipmentRegister.DailyEnergyYield
                ],
            },
        ),
        (40562, 40563): _build_range_payload(
            40562,
            40563,
            {
                registers.InverterEquipmentRegister.DailyEnergyYieldRealtime: values[
                    registers.InverterEquipmentRegister.DailyEnergyYieldRealtime
                ],
            },
        ),
    }

    class FlakyConnectSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._connect_attempts = 0

        def connect(self):
            self._connect_attempts += 1
            self.connect_calls += 1
            self._connected = self._connect_attempts > 1
            return self._connected

        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}

    def factory(**_kwargs):
        holder["instance"] = FlakyConnectSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    second = collector.getData()

    assert first is None
    assert second["/Ac/Power"] == 9000.0
    assert second["/Pv/V"] == 500.0
    assert holder["instance"].connect_calls == 2


@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), True, "invalid", "100", -(2**31), 2**31 - 1]
)
def test_invalid_live_power_cannot_arm_shadow_or_probe(bad):
    values = build_values()
    values[registers.InverterEquipmentRegister.ActivePower] = bad
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: FakeSun2000(values=values)
    )
    assert collector.getData()["/Ac/Power"] is None
    assert collector.power_sample_valid is False


@pytest.mark.parametrize(
    "name",
    [
        "DeviceStatus",
        "DailyEnergyYieldRealtime",
        "DailyEnergyYield",
        "PV1Current",
        "PV1Voltage",
    ],
)
def test_desynchronization_late_in_cycle_invalidates_previous_sample(name):
    class BrokenSocket(FakeSun2000):
        fail = False

        def read(self, register, **kwargs):
            if self.fail:
                if register.name == name:
                    raise cm.inverter.InvalidResponseError("mismatched transaction")
                if (
                    name == "DailyEnergyYield"
                    and register.name == "DailyEnergyYieldRealtime"
                ):
                    return None
            return super().read(register, **kwargs)

    client = BrokenSocket(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    assert collector.getData()["/Ac/Power"] == 9000
    assert collector.power_sample_valid
    client.fail = True
    with pytest.raises(cm.inverter.InvalidResponseError):
        collector.getData()
    assert collector.power_sample_valid is False
    client.fail = False
    assert collector.getData()["/Ac/Power"] == 9000
    assert collector.power_sample_valid


def test_rejected_legacy_power_block_is_not_a_valid_sample():
    class Rejected(FakeSun2000):
        def read_range(self, start, end_address, **kwargs):
            raise cm.inverter.UnsupportedRegisterError(start, end_address, None)

    collector = cm.ModbusDataCollector2000Delux(inverter_factory=Rejected)
    for _ in range(2):
        with pytest.raises(cm.inverter.UnsupportedRegisterError):
            collector.getData()
        assert collector.power_sample_valid is False


def test_truncated_group_retries_missing_members_using_individual_reads():
    class Partial(FakeSun2000):
        def read_range(self, start, end_address, **kwargs):
            if start == 32016:
                raise cm.inverter.UnsupportedRegisterError(start, end_address, None)
            return b"\x00\x00"

    client = Partial(values=build_values())
    collector = cm.ModbusDataCollector2000Delux(inverter_factory=lambda **_: client)
    data = collector.getData()
    assert data["/Ac/Power"] == 9000
    assert data["/Pv/V"] is None
    assert registers.InverterEquipmentRegister.PV1Voltage not in client.read_calls
    assert registers.InverterEquipmentRegister.ActivePower in client.read_calls
