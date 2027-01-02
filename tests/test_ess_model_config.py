"""Check offline policy choices independently of the ModelConfig implementation."""

from dataclasses import FrozenInstanceError
from itertools import product

import pytest

from ess_lab_paths import DIAG
from ess_power_model import PowerLimitModel

SWITCHES = (
    "source_policy",
    "dongle_guard",
    "check_inputs",
    "check_balance",
    "forecast",
    "adaptive",
    "continuous_feedback",
    "responsive",
    "anticipate",
    "guard_owner",
)


def test_all_policy_combinations():
    # Allowed tiers: plain, source, protected source, then verified inputs.
    # Only verified inputs allow extras and the four cumulative reserve tiers.
    valid = set()
    for owner in (False, True):
        for level in range(3):
            valid.add((True,) * level + (False,) * (9 - level) + (owner,))
        for balance, forecast, continuous in product((False, True), repeat=3):
            for tier in range(4):
                valid.add(
                    (
                        True,
                        True,
                        True,
                        balance,
                        forecast,
                        tier >= 1,
                        continuous,
                        tier >= 2,
                        tier >= 3,
                        owner,
                    )
                )
    assert len(valid) == 70
    for flags in product((False, True), repeat=10):
        options = dict(zip(SWITCHES, flags, strict=True))
        if flags not in valid:
            with pytest.raises(ValueError):
                PowerLimitModel(**options)
            continue
        model = PowerLimitModel(**options)
        for key, switch in (
            ("Supply", "source_policy"),
            ("Evidence", "check_inputs"),
            ("ReserveWatts", "adaptive"),
            ("ForecastStepWatts", "forecast"),
            ("Ownership", "guard_owner"),
        ):
            assert (DIAG + key in model.paths) == options[switch]


@pytest.mark.parametrize("name", (*SWITCHES, "retained_limit"))
@pytest.mark.parametrize("bad", ["false", 0, 1, None])
def test_reject_non_boolean_switches(name, bad):
    with pytest.raises(ValueError):
        PowerLimitModel(**{**dict.fromkeys(SWITCHES, True), name: bad})


@pytest.mark.parametrize(
    "key",
    [
        "available",
        "gradient",
        "ceiling",
        "device_ttl",
        "confirmation_seconds",
        "min_interval",
        "readback_delay",
        "response_delay",
        "release_margin",
        "rise_hold",
    ],
)
def test_reject_boolean_as_number(key):
    with pytest.raises(ValueError):
        PowerLimitModel(**{key: True})


def test_model_uses_immutable_configuration_across_independent_runs():
    from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy

    config = ModelConfig(
        plant=PlantConfig(gradient=5, available=3000),
        policy=RecoveryPolicy.checked(forecast=True),
    )
    first, second = PowerLimitModel(config), PowerLimitModel(config)
    first.inverter.available = 0
    first.options["available"] = 1000
    assert second.inverter.available == first.options["available"] == 3000
    assert second.inverter.ramp == 1500
    assert second.paths[DIAG + "Evidence"] == "waiting"
    assert second.paths[DIAG + "ForecastStepWatts"] is None
    with pytest.raises(FrozenInstanceError):
        config.policy.forecast = False
    with pytest.raises(ValueError):
        PowerLimitModel(config, forecast=False)
    with pytest.raises(TypeError):
        PowerLimitModel(forecats=True)


@pytest.mark.parametrize(
    "key,invalid",
    [
        ("available", float("nan")),
        ("available", float("inf")),
        ("gradient", "5"),
        ("gradient", 0),
        ("ceiling", 30001),
        ("device_ttl", 0),
        ("response_delay", 11),
        ("readback_delay", 61),
    ],
)
def test_incompatible_plant_settings_fail_before_use(key, invalid):
    with pytest.raises(ValueError):
        PowerLimitModel(**{key: invalid})
