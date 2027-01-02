"""Venus LocalSettings schema and validation independent of D-Bus."""

from . import config


def instance(value: object, expected: str) -> int:
    role, _, number = str(value).partition(":")
    if role != expected or not number.isdecimal() or int(number) > 32767:
        raise ValueError(f"Invalid {expected} instance")
    return int(number)


def position(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        result = int(value)
    except (ValueError, OverflowError):
        return None
    if not isinstance(value, str) and value != result:
        return None
    return result if 0 <= result <= 2 else None


def supported_settings() -> dict[str, list[str | int | float]]:
    """Fresh mutable entries for SettingsDevice, in Venus field order."""
    return {
        "modbus_host": [
            "/Settings/HuaweiSUN2000/ModbusHost",
            config.DEFAULT_MODBUS_HOST,
            "",
            "",
            0,
        ],
        "modbus_port": [
            "/Settings/HuaweiSUN2000/ModbusPort",
            config.DEFAULT_MODBUS_PORT,
            1,
            65536,
            0,
        ],
        "modbus_unit": [
            "/Settings/HuaweiSUN2000/ModbusUnit",
            config.DEFAULT_MODBUS_UNIT,
            0,
            247,
            0,
        ],
        "phase_type_override": [
            "/Settings/HuaweiSUN2000/PhaseTypeOverride",
            config.DEFAULT_PHASE_TYPE_OVERRIDE,
            "",
            "",
            0,
        ],
        "custom_name": [
            "/Settings/HuaweiSUN2000/CustomName",
            config.DEFAULT_CUSTOM_NAME,
            "",
            "",
            0,
        ],
        "position": [
            "/Settings/HuaweiSUN2000/Position",
            config.DEFAULT_POSITION,
            0,
            2,
            0,
        ],
        "update_time_ms": [
            "/Settings/HuaweiSUN2000/UpdateTimeMS",
            config.DEFAULT_UPDATE_TIME_MS,
            1000,
            100000,
            0,
        ],
        "power_correction_factor": [
            "/Settings/HuaweiSUN2000/PowerCorrectionFactor",
            config.DEFAULT_POWER_CORRECTION_FACTOR,
            0.001,
            100.0,
            0,
        ],
        "smart_meter": [
            "/Settings/HuaweiSUN2000/SmartMeter",
            config.DEFAULT_SMART_METER,
            0,
            config.SMART_METER_INDICATORS,
            0,
        ],
        "power_probe": [
            "/Settings/HuaweiSUN2000/PowerProbe",
            config.DEFAULT_POWER_PROBE,
            0,
            1,
            0,
        ],
        "shadow_mode": [
            "/Settings/HuaweiSUN2000/ShadowMode",
            config.DEFAULT_SHADOW_MODE,
            0,
            1,
            0,
        ],
        # "HuaweiSUN2000" is our unique id for the moment. This needs some more
        # thought if more than one inverter shall be supported.
        # Unfortunately we can't use the serial number, because we need the config
        # in order to get that one, so we have a catch-22.
        "vrm_instance": [
            "/Settings/Devices/HuaweiSUN2000/ClassAndVrmInstance",
            "pvinverter:1",
            "",
            "",
            0,
        ],
    }
