"""Connector cache and data validity."""

from driver_lab.measurements import (
    COMBINED_LIVE_RANGE_KEY,
    DiagnosticDongle,
    FakeSun2000,
    MAIN_RANGE_KEY,
    PV_INPUT_RANGE_KEY,
    _build_combined_live_range_payload,
    _build_main_range_payload,
    _build_pv_input_range_payload,
    _build_range_payload,
    build_values,
    cm,
    registers,
)


def test_get_data_reuses_cached_auxiliary_ranges_between_refresh_windows():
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

    class CachedRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedRangeSun2000(values=values)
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

    assert first["/Ac/Energy/Today"] == 12340.0
    assert second["/Ac/Energy/Today"] == 12340.0
    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
    ]


def test_get_data_reuses_cached_pv_input_values_after_transient_range_failure():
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

    class FlakyPvRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._pv_reads = 0

        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            if (start_address, end) == PV_INPUT_RANGE_KEY:
                self._pv_reads += 1
                if self._pv_reads > 1:
                    raise RuntimeError("temporary PV read failure")
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = FlakyPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 1.0
    second = collector.getData()

    assert first["/Pv/V"] == 500.0
    assert first["/Pv/I"] == 19.0
    assert second["/Pv/V"] == 500.0
    assert second["/Pv/I"] == 19.0
    assert holder["instance"].read_range_calls[0] == (
        *COMBINED_LIVE_RANGE_KEY,
        None,
        None,
    )
    assert (*PV_INPUT_RANGE_KEY, None, None) not in holder["instance"].read_range_calls
    assert (*PV_INPUT_RANGE_KEY, 1, 0) not in holder["instance"].read_range_calls


def test_get_data_reuses_cached_pv_input_values_within_refresh_window():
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

    class CachedPvRangeSun2000(FakeSun2000):
        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    first = collector.getData()
    now["value"] = 1.0
    second = collector.getData()

    assert first["/Pv/V"] == 500.0
    assert second["/Pv/V"] == 500.0
    assert (
        holder["instance"].read_range_calls.count(
            (*COMBINED_LIVE_RANGE_KEY, None, None)
        )
        == 1
    )
    assert (
        holder["instance"].read_range_calls.count((*PV_INPUT_RANGE_KEY, None, None))
        == 0
    )


def test_get_data_refreshes_cached_pv_input_values_after_interval():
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

    class RefreshingPvRangeSun2000(FakeSun2000):
        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = RefreshingPvRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 3.0
    collector.getData()

    assert (
        holder["instance"].read_range_calls.count(
            (*COMBINED_LIVE_RANGE_KEY, None, None)
        )
        == 1
    )
    assert (*COMBINED_LIVE_RANGE_KEY, 1, 0) in holder["instance"].read_range_calls


def test_get_data_refreshes_cached_energy_ranges_after_interval():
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

    class CachedRangeSun2000(FakeSun2000):
        def read_range(self, start_address, quantity=0, end_address=0, **_kwargs):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = CachedRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 11.0
    collector.getData()

    assert holder["instance"].read_range_calls == [
        COMBINED_LIVE_RANGE_KEY,
        (30075, 30076),
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
        COMBINED_LIVE_RANGE_KEY,
        (32106, 32107),
        (32114, 32115),
        (40562, 40563),
    ]


def test_cached_auxiliary_refresh_uses_single_attempt_transport_policy():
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

    class RetryAwareRangeSun2000(FakeSun2000):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.read_range_calls = []

        def read_range(
            self,
            start_address,
            quantity=0,
            end_address=0,
            retries=None,
            retry_delay=None,
            **_kwargs,
        ):
            end = end_address if end_address else start_address + quantity - 1
            self.read_range_calls.append((start_address, end, retries, retry_delay))
            return batch_payloads[(start_address, end)]

    holder = {}
    now = {"value": 0.0}

    def factory(**_kwargs):
        holder["instance"] = RetryAwareRangeSun2000(values=values)
        return holder["instance"]

    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=factory,
        power_correction_factor=1.0,
        time_fn=lambda: now["value"],
    )
    collector.set_phase_type("Single-phase")

    collector.getData()
    now["value"] = 11.0
    collector.getData()

    assert holder["instance"].read_range_calls == [
        (*COMBINED_LIVE_RANGE_KEY, None, None),
        (30075, 30076, None, None),
        (32106, 32107, None, None),
        (32114, 32115, None, None),
        (40562, 40563, None, None),
        (*COMBINED_LIVE_RANGE_KEY, 1, 0),
        (32106, 32107, 1, 0),
        (32114, 32115, 1, 0),
        (40562, 40563, 1, 0),
    ]


def test_auxiliary_cache_refreshes_at_exact_deadline_and_retries_after_failure():
    class Auxiliary(FakeSun2000):
        attempts = 0

        def read_range(self, start, end_address, **kwargs):
            if start != 32106:
                raise TimeoutError("fall back")
            self.attempts += 1
            if self.attempts == 2:
                raise TimeoutError("missed refresh")
            return (100 * self.attempts).to_bytes(4, "big")

    client = Auxiliary(values=build_values())
    now = 10
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **_: client, time_fn=lambda: now
    )
    for now, energy, attempts in [(10, 1, 1), (19.99, 1, 1), (20, 1, 2), (20.01, 3, 3)]:
        assert collector.getData()["/Ac/Energy/Forward"] == energy
        assert client.attempts == attempts


def test_cached_groups_are_isolated_and_empty_refresh_cannot_extend_freshness():
    from dbus_huaweisun2000_pvinverter.modbus_groups import GroupCache

    group = dict(start=10, end=11, refresh_interval_s=5, registers={})
    now = 100
    cache = GroupCache(lambda: now)
    other = GroupCache(lambda: now)
    sample = {"watts": 2300}
    cache.store(group, sample)
    sample["watts"] = 0
    assert other.lookup(group) is None
    assert cache.lookup(group) == {"watts": 2300}
    now += 4
    cache.store(group, {})
    assert cache.fresh(group, cache.lookup(group))
    assert not cache.fresh(group, None)
    now += 1
    assert not cache.fresh(group, cache.lookup(group))
    assert cache.stamp(group, 0) == 100


def test_clock_regression_never_reuses_future_block_as_fresh():
    client = DiagnosticDongle(values=build_values())
    now = 100
    collector = cm.ModbusDataCollector2000Delux(
        inverter_factory=lambda **kw: client, time_fn=lambda: now
    )
    collector.getData()
    now -= 1
    collector.getData()
    assert client.read_range_calls.count(COMBINED_LIVE_RANGE_KEY) == 2
    assert client.read_range_calls.count((30075, 30076)) == 2
