"""Physical and protocol invariants using synthetic samples and virtual clocks."""

from datetime import UTC
import os
from pathlib import Path
import struct
import sys

from hypothesis import given, settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, rule

from dbus_huaweisun2000_pvinverter.meter_energy import MeterEnergy
from dbus_huaweisun2000_pvinverter.polling import PollState
from dbus_huaweisun2000_pvinverter.power_shadow import PowerShadow
from dbus_huaweisun2000_pvinverter.smart_meter import decode_meter
from dbus_huaweisun2000_pvinverter.shadow_targets import charge_budget

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from ess_source_recovery import SourceRecovery  # noqa: E402

# Keep expensive sequence tests separate from the six high-volume properties.
extended = os.environ.get("HUAWEI_STRESS") == "1"
examples = settings(
    max_examples=20000 if extended else 150, deadline=None, print_blob=True
)
watts = st.integers(-30000, 30000)
phases = st.tuples(watts, watts, watts)


def pv(generation):
    return {
        "/Ac/Power": generation,
        "/Ac/MaxPower": 30000,
        "/Ac/NumberOfPhases": 3,
        "/Diagnostics/DeviceStatus": 512,
    }


def meter(values, stamp):
    # Wire offsets are independent of the driver's register definitions.
    raw = bytearray(78)
    raw[1] = raw[51] = raw[77] = 1
    struct.pack_into(">i", raw, 26, sum(values))
    struct.pack_into(">iii", raw, 64, *values)
    return dict(decode_meter(raw), LastUpdateTimestamp=stamp)


@examples
@given(phases, st.integers(1, 30000))
def test_signed_meter_block_bounds_both_symmetric_targets(values, generation):
    reading = meter(values, 100)
    result = PowerShadow().update(pv(generation), 100, reading, 100)
    assert result["GridPower"] == -sum(values)
    assert result["Total/Target"] == min(30000, max(0, generation - sum(values)))
    assert result["PerPhase/Target"] == min(30000, max(0, generation - 3 * max(values)))
    assert 0 <= result["PerPhase/Limit"] <= result["Total/Limit"] <= 30000


@examples
@given(phases, st.integers(1, 30000), st.integers(1, 120))
def test_replayed_or_expired_pair_clears_live_estimates(values, generation, elapsed):
    shadow = PowerShadow()
    reading = meter(values, 100)
    assert shadow.update(pv(generation), 100, reading, 100)["State"] == "active"
    result = shadow.update(pv(generation), 100 + elapsed, reading, 100 + elapsed)
    assert result["State"] == "stale"
    assert result["Total/Limit"] is result["PerPhase/Limit"] is None


@examples
@given(
    phases,
    st.sampled_from(
        [True, False, None, "0", float("nan"), float("inf"), -float("inf")]
    ),
)
def test_non_numeric_or_nonfinite_power_cannot_enable_a_limit(values, bad):
    result = PowerShadow().update(pv(bad), 100, meter(values, 100), 100)
    assert result["State"] == "invalid-power"
    assert result["Total/Limit"] is result["PerPhase/Limit"] is None


@examples
@given(
    st.integers(0, 10**8),
    st.integers(0, 10**8),
    st.integers(0, 100000),
    st.integers(0, 100000),
)
def test_midnight_preserves_yesterday_and_excludes_lifetime_energy(imp, exp, buy, sell):
    energy = MeterEnergy(zone=UTC)
    row = {
        "State": "online",
        "LastUpdateTimestamp": 86400,
        "Energy/Import": imp / 100,
        "Energy/Export": exp / 100,
    }
    energy.observe(row)
    row.update(
        {
            "LastUpdateTimestamp": 172800,
            "Energy/Import": (imp + buy) / 100,
            "Energy/Export": (exp + sell) / 100,
        }
    )
    energy.observe(row)
    assert energy.reading().balance == 0
    assert energy.select(1)
    assert energy.reading().balance == (buy - sell) / 100


@examples
@given(st.integers(100, 60000), st.integers(1, 64), watts)
def test_backoff_is_bounded_and_fresh_pv_resumes_normal_polling(base, failures, power):
    state = PollState(base)
    for _ in range(failures):
        state = state.failure()
        assert max(5000, base) <= state.delay_ms <= max(30000, base)
    state = state.success(pv(power), 123, 1)
    assert state.delay_ms == base
    assert state.consecutive == 0 and state.failures == failures


@examples
@given(
    soc=st.integers(0, 100),
    bms=st.integers(0, 500),
    vebus=st.integers(0, 500),
    a=st.integers(0, 100),
    b=st.integers(0, 100),
)
def test_charge_headroom_respects_full_soc_bms_and_both_solar_chargers(
    soc, bms, vebus, a, b
):
    row = dict(
        Soc=soc,
        Voltage=48,
        BmsControl=1,
        BatteryConnected=1,
        ChargeCurrentLimit=bms,
        VebusChargeCurrentLimit=vebus,
    )
    for index, current in enumerate((a, b), 1):
        prefix = f"Mppt{index}/"
        row[prefix + "Connected"] = 1
        row[prefix + "Voltage"] = 48
        row[prefix + "Current"] = current
        row[prefix + "Instance"] = index
    watts_left = charge_budget(row)
    assert 0 <= watts_left <= 48 * vebus
    if soc == 100 or a + b >= bms:
        assert watts_left == 0
    else:
        assert watts_left // 48 + a + b <= bms
        assert watts_left == 48 * min(vebus, bms - a - b)
    row["BatteryConnected"] = 0
    assert charge_budget(row) is None


class Transfers(RuleBasedStateMachine):
    """A simulated inverter applies a command only when the link delivers it."""

    def __init__(self):
        super().__init__()
        self.now = 0
        self.limit = 30000
        self.policy = SourceRecovery("test", 30000, 90)
        self.offline = False

    @rule()
    def lose_link(self):
        plan = self.policy.tick(self.now, None, None, source=None)
        assert plan.command_watts is None
        self.now += 1
        self.offline = True

    @rule()
    def restart_with_journal(self):
        record = self.policy.record
        self.policy = SourceRecovery("test", 30000, 90)
        self.policy.record = record
        self.lose_link()

    @rule(
        source=st.sampled_from(["grid", "generator", "island", None]),
        request=st.one_of(st.none(), st.integers(0, 30000)),
        delivered=st.booleans(),
    )
    def sample(self, source, request, delivered):
        plan = self.policy.tick(self.now, request, self.limit, source=source)
        command = plan.command_watts
        if self.offline:
            assert command is None  # The first readback cannot establish ownership.
        if source in ("generator", None):
            assert command in (None, 0)
        if command is not None:
            assert 0 <= command <= 30000
            if source == "island":
                assert command <= self.limit
            if delivered:
                self.limit = command
        self.offline = False
        self.now += 1


TestTransfers = Transfers.TestCase
TestTransfers.settings = settings(
    max_examples=500 if extended else 60,
    stateful_step_count=50,
    deadline=None,
    print_blob=True,
)
