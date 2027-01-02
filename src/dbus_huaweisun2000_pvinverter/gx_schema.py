"""Common GX field names for live polling and offline replay."""

PREFIX = "com.victronenergy."
SYSTEM = {
    "Source": "/Ac/ActiveIn/Source",
    "Soc": "/Dc/Battery/Soc",
    "Voltage": "/Dc/Battery/Voltage",
    "BatteryPower": "/Dc/Battery/Power",
    "BmsControl": "/Control/BmsParameters",
    "Hub": "/Hub",
    "DynamicEssActive": "/DynamicEss/Active",
    "DynamicEssError": "/DynamicEss/ErrorCode",
}
SETTINGS = {
    "AcInput1": "/Settings/SystemSetup/AcInput1",
    "AcInput2": "/Settings/SystemSetup/AcInput2",
    "Hub4Mode": "/Settings/CGwacs/Hub4Mode",
    "BatteryLifeState": "/Settings/CGwacs/BatteryLife/State",
    "GridSetpoint": "/Settings/CGwacs/AcPowerSetPoint",
}
BATTERY = {
    "BatteryConnected": "/Connected",
    "ChargeCurrentLimit": "/Info/MaxChargeCurrent",
}
VEBUS = {
    "VebusConnected": "/Connected",
    "Phases": "/Ac/NumberOfPhases",
    "EssAssistant": "/Hub4/AssistantId",
    "ActiveInput": "/Ac/ActiveIn/ActiveInput",
    "VebusChargeCurrentLimit": "/BatteryOperationalLimits/MaxChargeCurrent",
    **{f"L{i}/OutputPower": f"/Ac/Out/L{i}/P" for i in (1, 2, 3)},
    **{f"L{i}/InputPower": f"/Ac/ActiveIn/L{i}/P" for i in (1, 2, 3)},
}
MPPT = {
    "Instance": "/DeviceInstance",
    "Connected": "/Connected",
    "Voltage": "/Dc/0/Voltage",
    "Current": "/Dc/0/Current",
}
FIELDS = (
    *SYSTEM,
    *SETTINGS,
    *BATTERY,
    *VEBUS,
    *(f"Mppt{i}/{key}" for i in (1, 2) for key in MPPT),
)

# Re-read control inputs on their pinned owners. Instantaneous power, current
# and voltage can legitimately move between two consecutive replies.
CONTROL_FIELDS = frozenset(
    {
        "Source",
        "Soc",
        "BmsControl",
        "Hub",
        "DynamicEssActive",
        "DynamicEssError",
        *SETTINGS,
        *BATTERY,
        "VebusConnected",
        "Phases",
        "EssAssistant",
        "ActiveInput",
        "VebusChargeCurrentLimit",
        *(f"Mppt{i}/{key}" for i in (1, 2) for key in ("Instance", "Connected")),
    }
)
