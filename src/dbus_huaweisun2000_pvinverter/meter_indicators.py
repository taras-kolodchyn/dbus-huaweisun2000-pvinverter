"""Read-only Huawei Smart Meter inputs for the GX and VRM Switches panes."""

from . import __version__

SERVICE_NAME = "com.victronenergy.switch.huawei_smart_meter"
GROUP = "Huawei Smart Meter"
# Victron virtual switch product and ShowUIInput flags for local and remote UIs.
PRODUCT_ID = 0xC069
LOCAL_AND_REMOTE = 0x02 | 0x04

# Keep channel numbers and discrete state codes stable across restarts.
STATES = {
    "waiting": "Waiting",
    "online": "Online",
    "partial": "Partial",
    "offline": "Offline",
    "inverter-offline": "Inverter offline",
    "read-error": "Read error",
    "identifying": "Identifying",
    "mismatch": "Model mismatch",
    "unavailable": "Unavailable",
}
STATE_CODES = {key: index for index, key in enumerate(STATES)}

# Channel 0 is the discrete meter state. The rest use Huawei's signed values.
# Index, snapshot field, display name, primary label, unit, decimal places.
MEASUREMENTS = (
    (1, "Power", "Total power", "+Exp / -Imp", "W", 0),
    (2, "L1/Power", "L1 power", "+Exp / -Imp", "W", 0),
    (3, "L2/Power", "L2 power", "+Exp / -Imp", "W", 0),
    (4, "L3/Power", "L3 power", "+Exp / -Imp", "W", 0),
    (5, "Energy/Import", "Imported energy", "Total", "kWh", 2),
    (6, "Energy/Export", "Exported energy", "Total", "kWh", 2),
    (7, "Frequency", "Grid frequency", "AC", "Hz", 2),
)


class MeterIndicators:
    def __init__(self, service, instance):
        self._service = service
        # The virtual display stays available to report loss of the meter.
        for path, value in {
            "/Mgmt/ProcessName": __file__,
            "/Mgmt/ProcessVersion": __version__,
            "/Mgmt/Connection": "SUN2000 Smart Meter diagnostics",
            "/DeviceInstance": instance,
            "/ProductId": PRODUCT_ID,
            "/ProductName": GROUP,
            "/CustomName": GROUP,
            "/Serial": "HuaweiSUN2000Meter",
            "/FirmwareVersion": 0,
            "/HardwareVersion": 0,
            "/Connected": 1,
            "/State": 0x100,
        }.items():
            service.add_path(path, value, writeable=False)

        self._add_input(0, "Meter", "Status", STATE_CODES["waiting"])
        service.add_path(
            "/GenericInput/0/Settings/Labels", list(STATES.values()), writeable=False
        )
        for index, _, name, label, unit, decimals in MEASUREMENTS:
            self._add_input(index, name, label, None)
            path = f"/GenericInput/{index}/Settings/"
            service.add_path(path + "Unit", unit, writeable=False)
            service.add_path(path + "Decimals", decimals, writeable=False)
        service.register()

    def _add_input(self, index, name, label, value):
        kind = 0 if index == 0 else 1  # Discrete or numeric without a range
        for suffix, initial in {
            "Name": name,
            "Settings/CustomName": name,
            "Settings/Group": GROUP,
            "Settings/PrimaryLabel": label,
            "Settings/Type": kind,
            "Settings/ValidTypes": 1 << kind,
            "Settings/ShowUIInput": LOCAL_AND_REMOTE if value is not None else 0,
            "Value": value,
            "Status": int(value is None),
        }.items():
            self._service.add_path(
                f"/GenericInput/{index}/{suffix}", initial, writeable=False
            )

    def publish(self, snapshot):
        state = snapshot["State"]
        with self._service as paths:
            paths["/GenericInput/0/Value"] = STATE_CODES.get(
                state, STATE_CODES["unavailable"]
            )
            for index, field, *_ in MEASUREMENTS:
                root = f"/GenericInput/{index}/"
                value = snapshot[field] if state in ("online", "partial") else None
                # Hide invalid channels, including unused phases. Zero is valid.
                paths[root + "Value"] = value
                paths[root + "Status"] = int(value is None)
                paths[root + "Settings/ShowUIInput"] = (
                    LOCAL_AND_REMOTE if value is not None else 0
                )
