"""Grid-connected Quattro power and command handling without D-Bus or hardware."""

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from quattro_balance import (  # noqa: E402
    CAPACITY_WS,
    DC_V,
    DISCHARGE_A,
    ETA,
    PHASES,
    ZERO,
    QuattroBank,
    balance,
    summarize,
)

LOADS = (2000, 3000, 4000)


def test_total_regulates_the_sum_without_moving_energy_between_phases():
    f = balance(1, 1, LOADS, 7750, (0, 0, 50))
    assert f.converter == pytest.approx((400,) * 3)
    assert f.grid == pytest.approx((-2950 / 3, 50 / 3, 3050 / 3))
    assert sum(f.grid) == pytest.approx(50)
    assert f.transfer == 0
    assert f.battery == pytest.approx(-1200 / ETA)
    assert f.loss == pytest.approx(-f.battery - 1200)


def test_per_phase_can_transfer_through_dc_even_with_both_bms_limits_zero():
    f = balance(2, 1, LOADS, 9000, ZERO, discharge=0)
    assert f.converter == pytest.approx((-1000, 0, 1000 * ETA**2))
    assert f.transfer == pytest.approx(950)
    assert f.grid == pytest.approx((0, 0, 97.5))
    assert f.battery == 0
    assert f.loss == pytest.approx(97.5)
    assert f.error == pytest.approx(0, abs=1e-8)


def test_identical_grid_flows_for_equivalent_targets_on_either_side():
    out = balance(2, 1, LOADS, 7500, (15, 25, 10))
    upstream = balance(2, 2, LOADS, 7500, (2515, 2525, 2510))
    assert out.grid == pytest.approx((15, 25, 10))
    assert upstream.grid == pytest.approx(out.grid)
    assert upstream.converter == pytest.approx(out.converter)
    assert upstream.active_in == pytest.approx((2515, 2525, 2510))
    assert upstream.output == LOADS
    assert out.active_in == out.grid
    assert out.output == (-500, 500, 1500)


@pytest.mark.parametrize("mode", [1, 2])
def test_load_rejection_cannot_charge_full_battery(mode):
    f = balance(mode, 1, ZERO, 14000, (10, 20, 20))
    assert f.converter == ZERO
    assert f.battery == f.transfer == f.loss == 0
    assert sum(f.grid) == pytest.approx(-14000)


def test_phase_limits_and_common_discharge_ceiling():
    f = balance(2, 1, (0, 30000, 30000), 30000, ZERO)
    assert f.converter == pytest.approx((-140 * DC_V / ETA, 8000, 8000))
    assert f.transfer == pytest.approx(140 * DC_V)
    g = balance(2, 1, (10000,) * 3, 0, ZERO)
    assert g.battery == pytest.approx(-DC_V * DISCHARGE_A)
    assert g.converter == pytest.approx((DC_V * DISCHARGE_A * ETA / 3,) * 3)


def test_commands_are_atomic_repeated_and_expire():
    bank = QuattroBank()
    bank.receive(1, PHASES[0], 12)
    bank.receive(2, PHASES[1], 23)
    bank.receive(2, PHASES[2], 34)
    assert bank.step(2, 2, 1, LOADS, 0).converter == ZERO
    for tick in (3, 6):
        for phase, target in zip(reversed(PHASES), (34, 23, 12)):
            bank.receive(tick, phase, target)
        assert bank.step(tick, 2, 1, LOADS, 0).grid == pytest.approx((12, 23, 34))
    assert bank.step(10, 2, 1, LOADS, 0).grid == pytest.approx((12, 23, 34))
    assert bank.step(11, 2, 1, LOADS, 0).converter == ZERO
    assert bank.active_ticks == 3
    assert bank.soc == pytest.approx(100 - 3 * (9000 - 69) / ETA / CAPACITY_WS * 100)


def test_summary_separates_phase_export_from_net_export():
    flows = [balance(1, 1, LOADS, pv) for pv in (12000, 7500)]
    totals = summarize(flows)
    assert totals["net_export_wh"] == round(3000 / 3600, 4)
    assert totals["phase_export_wh"] == [round(w / 3600, 4) for w in (2500, 1000, 0)]


@pytest.mark.parametrize(
    "targets", [(1, 2), (0, float("nan"), 0), (0, 0, float("inf"))]
)
def test_invalid_setpoints_are_rejected(targets):
    with pytest.raises(ValueError, match="setpoints"):
        balance(2, 1, LOADS, 9000, targets)


@pytest.mark.parametrize(
    "changes",
    [
        dict(mode=0),
        dict(position=3),
        dict(loads=LOADS[:2]),
        dict(loads=(2000, float("nan"), 4000)),
        dict(pv=-1),
        dict(mppt=float("inf")),
        dict(discharge=-1),
        dict(charge=True),
    ],
)
def test_unusable_topology_or_nonphysical_limits_reject_the_tick(changes):
    inputs = dict(mode=1, position=1, loads=LOADS, pv=9000)
    with pytest.raises(ValueError):
        balance(**{**inputs, **changes})


def test_unknown_priority_cannot_change_ac_and_mppt_sharing():
    with pytest.raises(ValueError, match="priority"):
        QuattroBank(priority="both")
