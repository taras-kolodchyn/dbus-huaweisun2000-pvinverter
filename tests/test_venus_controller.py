"""Offline checks for the stock controller fixture. No vendor binary needed."""

from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "integration"))
import check_venus_controller as lab  # noqa: E402
import prepare_venus_controller as staging  # noqa: E402


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("mode, watts", [(1, 8950), (2, 5950)])
def test_shadow_reference_matches_site_balance(position, mode, watts):
    assert lab.expected(mode, position, lab.LOADS) == watts
    assert lab.expected(mode, position, (0, 0, 0)) == 0


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("power", [0, 5950, 7750, 8950, 12000])
def test_synthetic_site_tracks_generation(position, power):
    grid, ve = lab.measurements(lab.balance(1, position, lab.LOADS, power))
    assert grid["/Ac/Power"] == pytest.approx(9000 - power)
    assert ve["/Ac/ActiveIn/P"] == pytest.approx(
        9000 - power if position == 1 else 9000
    )
    assert ve["/Ac/Out/P"] == pytest.approx(9000 - power if position == 1 else 9000)
    for i, load in enumerate(lab.LOADS, 1):
        assert grid[f"/Ac/L{i}/Power"] == pytest.approx(load - power / 3)
        assert ve[f"/Ac/Out/L{i}/P"] == pytest.approx(
            load - (power / 3 if position == 1 else 0)
        )
        assert ve[f"/Ac/ActiveIn/L{i}/P"] == ve[f"/Ac/Out/L{i}/P"]
    if power == 7750:
        assert grid["/Ac/L1/Power"] == pytest.approx(-583.3333333)
        assert grid["/Ac/Power"] == pytest.approx(1250)


def test_controller_staging_verifies_packages_before_extraction(tmp_path, monkeypatch):
    _, first = staging.MANIFEST.read_text().splitlines()[0].split()
    (tmp_path / Path(first).name).write_bytes(b"wrong release")
    monkeypatch.setattr(
        staging.subprocess,
        "check_output",
        lambda *a, **k: pytest.fail("unexpected process"),
    )
    with pytest.raises(ValueError, match="SHA-256"):
        staging.prepare(tmp_path, tmp_path / "root")
    assert not (tmp_path / "root").exists()
    with pytest.raises(ValueError, match="new directory"):
        staging.prepare(tmp_path, tmp_path)


def test_refuse_host_system_bus():
    with pytest.raises(RuntimeError, match="private Venus"):
        with lab.controller("system"):
            pytest.fail("unexpected controller")


def test_site_marks_setvalue_during_a_ramp_before_the_next_poll():
    site = lab.Site(2, 2, lab.LOADS, quattro=True)
    site.responses.append(dict(target_w=5950, readback_w=5950, response="above-limit"))
    site.request(10, 1589.5, True)
    site.responses.append(dict(target_w=5950, readback_w=5950, response="settled"))
    site.request(11, 1589.5, True)
    assert [r["overlap"] for r in site.requests] == [True, False]


def test_phase_commands_expire_before_feedback_can_authorize_a_rise():
    site = lab.Site(2, 2, lab.LOADS, quattro=True)
    for path in lab.PHASES:
        site.bank.receive(0, path, 2000)
    assert site.sample(4, 5000, 12000).phase_control
    assert not site.sample(5, 5000, 12000).phase_control
