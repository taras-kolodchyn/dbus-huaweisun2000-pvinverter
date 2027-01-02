"""LocalSettings fallback must work without D-Bus or a network connection."""

import pytest

from dbus_huaweisun2000_pvinverter.settings_fallback import SettingsDevice


@pytest.mark.parametrize("bad_override", [False, True])
def test_environment_values_are_typed_and_bad_numbers_keep_defaults(
    monkeypatch, bad_override
):
    for key, value in {
        "MODBUS_HOST": "lab.invalid",
        "MODBUS_PORT": "1502",
        "MODBUS_UNIT": "7",
        "PHASE_TYPE": "Three-phase",
        "UPDATE_TIME_MS": "5000",
        "POWER_CORRECTION": "0.98",
    }.items():
        if bad_override and key in ("MODBUS_PORT", "POWER_CORRECTION"):
            value = "invalid"
        monkeypatch.setenv("DBUS_HUAWEISUN2000_" + key, value)

    changes = []
    settings = SettingsDevice(
        supportedSettings={
            "modbus_port": ["test/port", 502],
            "power_correction_factor": ["test/correction", 1.0],
        },
        eventCallback=lambda *args: changes.append(args),
    )
    settings.addSettings({"modbus_unit": ["test/unit", 1]})
    assert settings["modbus_port"] == (502 if bad_override else 1502)
    assert settings["power_correction_factor"] == (1.0 if bad_override else 0.98)
    assert settings["modbus_host"] == "lab.invalid"
    assert settings["phase_type_override"] == "Three-phase"
    assert settings["update_time_ms"] == 5000
    assert not changes
    settings["modbus_unit"] = 3
    assert changes == [("modbus_unit", 7, 3)]


def test_fallback_keeps_each_device_independent():
    first, second = SettingsDevice(), SettingsDevice()
    for settings in (first, second):
        settings.addSettings({"shadow_mode": ["test/shadow", 0]})
    first["shadow_mode"] = 1
    assert first["shadow_mode"] == 1
    assert second["shadow_mode"] == 0
