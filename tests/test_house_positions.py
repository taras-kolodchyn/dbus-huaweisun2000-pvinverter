"""Only the isolated integration lab may call a real controller."""

from dataclasses import replace
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests/integration")]
from check_house_controller import HouseSite, check  # noqa: E402
from house_profile import Point  # noqa: E402


def point(t, **extra):
    return Point(t, (2100, 800, 1300), 1200, 500, 85, 8000, **extra)


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("mode", [1, 2])
def test_pv_enters_once_on_the_requested_side(position, mode):
    site = HouseSite(
        [point(0, position=2)], mode, 20, position=position, placement=True
    )
    feedback = site.sample(0, 1200, 1200)
    assert feedback.position == site.position == position
    flow = site.frames[0]
    assert flow.output == ((1700, 400, 900) if position == 1 else (2100, 800, 1300))
    assert sum(flow.grid) == pytest.approx(3000)
    assert abs(flow.error) < 1e-6


def test_no_source_transfer_or_unsupported_policies_in_paired_lab():
    with pytest.raises(ValueError):
        check([point(0)], 1, "anticipate", 0.5, 20, position=2)
    with pytest.raises(ValueError):
        check([point(0, grid=False)], 1, "placement", 0.5, 20, position=2)
    with pytest.raises(ValueError):
        check([point(0), point(3)], 1, "placement", 0.5, 20, position=1)


def test_paired_comparison_balances_energy_for_all_scenarios():
    from house_comparison import compare
    from house_dispatch import Schedule

    schedule = Schedule([dict(end_s=86400, target_soc=95, buy=2, sell=0)], 80)
    points = [
        point(t, start=t in (0, 22), position=2, outside=(15, -18, 3))
        for t in range(45)
    ]
    result = compare(points, 80, schedule)
    assert len(result) == 32
    assert (
        len(
            {
                (
                    r["mode"],
                    r["position"],
                    r["gradient"],
                    r["dispatch"],
                    r["mppt_enabled"],
                )
                for r in result
            }
        )
        == 32
    )
    for r in result:
        assert r["seconds"] == 45 and r["segments"] == 2
        assert r["max_balance_error_w"] < 1e-5
        assert r["pv_wh"] + r["curtailed_wh"] == pytest.approx(15)
        assert r["soc_min"] >= 80
        if not r["mppt_enabled"]:
            assert r["mppt_wh"] == 0
    assert len({r["charge_wh"] for r in result}) > 1


def test_comparison_reports_missing_and_never_crosses_a_gap():
    from house_comparison import compare

    assert compare([], 80, None) == []
    with pytest.raises(ValueError):
        compare([point(0, start=True), point(2)], 80, None)
    with pytest.raises(ValueError):
        compare([point(0, start=True, grid=False)], 80, None)
    assert len(compare([point(1, start=True)], 80, None)) == 16


def test_dispatch_adds_upstream_pv_once():
    from house_comparison import input_targets

    assert input_targets((10, 20, 30), 1200, 1) == (10, 20, 30)
    assert input_targets((10, 20, 30), 1200, 2) == (410, 420, 430)
    with pytest.raises(ValueError):
        input_targets((10, 20, 30), 1200, 0)


def test_upstream_pv_compensation_lags_and_never_crosses_segments():
    from house_comparison import compare

    def imports(points):
        cases = compare(points, 80, None)
        return {
            r["position"]: r["grid_import_wh"]
            for r in cases
            if r["mode"] == 1 and r["gradient"] == 5 and r["mppt_enabled"]
        }

    first = point(0, start=True)
    second = replace(point(1), pv=300)
    same = imports([first, replace(second, start=True)])
    assert same[1] == same[2]
    step = imports([first, second])
    assert step[2] - step[1] == pytest.approx(900 / 3600)
