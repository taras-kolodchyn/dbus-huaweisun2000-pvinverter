"""Calibrate only on earlier segments, never use holdout readings as inputs."""

from dataclasses import replace
import gzip
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from house_profile import Point  # noqa: E402
from test_victron_trace import record  # noqa: E402


def series(start=100, n=120, delay=2, eta=0.9, active=1, position=2):
    def demand(i):
        return (1200, 1950, 950, 1650)[(max(0, i) // 10) % 4]

    for i in range(n):
        net = demand(i)
        actual = demand(i - delay) - 350
        yield Point(
            time=start + i,
            loads=((net + 600) / 3,) * 3,
            pv=600,
            mppt=100,
            soc=85,
            charge=14000,
            start=i == 0,
            position=position,
            measured_grid=net - actual + 200,
            measured_battery=100 - actual / eta,
            gx_time=start + i,
            pair_time=start + i,
            ac_flow=(actual / 3,) * 3,
            outside=(100, 30, 70),
            dess_active=active,
            hub_mode=1,
        )


@pytest.mark.parametrize("position", [1, 2])
def test_known_plant_and_delay_recovered_without_replaying_the_answers(position):
    from calibrate_house import evaluate

    fit = list(series(position=position))
    test = list(series(1000, position=position))
    r = evaluate(fit, test)
    (group,) = r["groups"]
    p = group["profile"]
    assert p["eta"] == 0.9 and p["delay_s"] == 2 and p["margin_w"] == 300
    assert p["upstream_w"] == [100, 30, 70]
    assert group["dess"] == "active" and group["position"] == position
    assert group["validation"]["calibrated"]["grid_mae_w"] < 0.01
    assert group["validation"]["calibrated"]["battery_mae_w"] < 0.01
    assert group["validation"]["calibrated"]["max_balance_error_w"] < 1e-6
    assert group["validation"]["improved"]
    changed = [
        replace(
            x,
            outside=(900,) * 3,
            measured_battery=0,
            measured_grid=0,
            ac_flow=(1, 2, 3),
        )
        for x in test
    ]
    after = evaluate(fit, changed)["groups"][0]
    assert after["profile"] == p
    for model in ("baseline", "calibrated"):
        v = after["validation"][model]
        assert v["energy_wh"] == group["validation"][model]["energy_wh"]
        assert v["grid_mae_w"] > 0


def test_groups_separate_dess_modes_and_reject_insufficient_samples():
    from calibrate_house import evaluate

    xs = list(series()) + list(series(300, active=0, delay=0, eta=0.95))
    result = evaluate(xs, list(series(600)) + list(series(800, active=None)))
    groups = {g["dess"]: g for g in result["groups"]}
    assert groups["inactive"]["profile"]["delay_s"] == 0
    assert groups["inactive"]["validation"] is None
    assert groups["unknown"]["profile"] is None
    assert groups["active"]["profile"]["delay_s"] == 2
    assert result["validated_s"] == 120 and result["unmatched_s"] == 120
    tiny = [replace(x, pair_time=100, gx_time=100) for x in series(n=50)]
    assert evaluate(tiny, list(series(600)))["groups"][0]["profile"] is None


def test_constant_load_no_delay_fit_and_bounds_not_extrapolated():
    from calibrate_house import evaluate

    points = [
        replace(x, loads=(600,) * 3, ac_flow=(300,) * 3, measured_battery=-3000)
        for x in series()
    ]
    p = evaluate(points, [])["groups"][0]["profile"]
    assert p["delay_s"] is None and p["eta"] is None
    assert p["transitions"] == 0 and p["eta_samples"] == 120


def test_holdout_split_uses_whole_contiguous_segments():
    from calibrate_house import evaluate

    data = list(series()) + list(series(300)) + list(series(500))
    r = evaluate(data)
    assert r["training_s"] == 240 and r["validated_s"] == 120
    assert r["last_training"] < r["first_validation"]
    assert evaluate(list(series()))["validated_s"] == 0
    with pytest.raises(ValueError):
        evaluate(data, data)
    with pytest.raises(ValueError):
        evaluate(data, list(series(50)))
    with pytest.raises(ValueError):
        evaluate(data[::-1])
    with pytest.raises(ValueError):
        evaluate(data[:35] + data[36:])


@pytest.mark.parametrize("eta", [0, 0.79, 1.01, True, float("nan")])
def test_invalid_eta_never_changes_the_plant(eta):
    from quattro_balance import balance

    with pytest.raises(ValueError):
        balance(1, 2, (10,) * 3, 10, eta=eta)


def test_limit_is_immediate_even_when_response_is_delayed():
    from calibrate_house import evaluate

    fit = list(series())
    hold = [replace(x, soc=80, charge=0, mppt=0) for x in series(700)]
    v = evaluate(fit, hold, floor=80)["groups"][0]["validation"]
    assert v["calibrated"]["energy_wh"]["discharge"] == 0
    assert v["calibrated"]["energy_wh"]["charge"] == 0
    assert not v["improved"]


def test_cli_rejects_overlapping_files_and_reads_through_eof(tmp_path):
    tool = ROOT / "tools/calibrate_house.py"
    a, b = [tmp_path / (n + ".gz") for n in ("a", "b")]
    for f, t in ((a, 100), (b, 200)):
        f.write_bytes(
            gzip.compress(
                "\n".join(json.dumps(record(t + i)) for i in range(20)).encode()
            )
        )
    args = [sys.executable, "-IS", str(tool), str(a), "--validate"]
    data = json.loads(subprocess.check_output([*args, str(b)]))
    assert data["input"]["samples"] == data["validation_input"]["samples"] == 20
    assert subprocess.run([*args, str(a)], capture_output=True).returncode == 2
    b.write_bytes(b.read_bytes()[:-4])
    run = subprocess.run([*args, str(b)], capture_output=True)
    assert run.returncode == 2 and not run.stdout


def test_guard_reverts_for_unseen_soc_without_resetting_the_plant():
    from calibrate_house import evaluate

    earlier = list(series())
    later = [replace(x, soc=91) for x in series(700)]
    v = evaluate(earlier, later)["groups"][0]["validation"]
    assert v["outside_training_soc_s"] == len(later)
    assert v["guarded"] == v["baseline"]
    assert not v["guarded_improved"]
    assert v["calibrated"] != v["baseline"]


def test_mixed_soc_marks_only_unseen_seconds_and_preserves_balance():
    from calibrate_house import evaluate

    earlier = list(series())
    later = [
        replace(x, soc=91 if i in range(10, 20) else 85)
        for i, x in enumerate(series(700))
    ]
    v = evaluate(earlier, later)["groups"][0]["validation"]
    assert v["outside_training_soc_s"] == 10
    assert v["guarded"]["max_balance_error_w"] < 1e-6
    assert 0 < v["guarded"]["grid_mae_w"] < v["baseline"]["grid_mae_w"]


def test_model_reports_missed_export_even_with_good_average_fit():
    from calibrate_house import evaluate

    later = list(series(600))
    later[3] = replace(later[3], measured_grid=-3600)
    result = evaluate(list(series()), later)["groups"][0]["validation"]
    assert result["guarded_improved"]
    assert result["guarded"]["missed_export_wh"] == 1
    assert result["guarded"]["missed_export_s"] == 1
    assert "missed-export" in result["warnings"]
