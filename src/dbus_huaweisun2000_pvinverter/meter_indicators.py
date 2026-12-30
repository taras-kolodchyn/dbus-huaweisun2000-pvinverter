"""Huawei Smart Meter indicators and a display-only period selector."""

from . import __version__
from .meter_energy import MeterEnergy, PERIODS, valid_period

SERVICE_NAME = "com.victronenergy.switch.huawei_smart_meter"
GROUP = "Huawei Smart Meter"
# Victron virtual switch product and ShowUIInput flags for local and remote UIs.
PRODUCT_ID = 0xC069
LOCAL, REMOTE = 0x02, 0x04
LOCAL_AND_REMOTE = LOCAL | REMOTE
REMOTE_OFFSET = 10
SIGNED = (1, 2, 3, 4, 8)
SELECTOR = "/SwitchableOutput/output_1/"
DROPDOWN = 6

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
HISTORY_LABELS = ["No data", "Partial"]
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

# The meter diagnostics keep Huawei's native signs. Match Victron on the displays.
# Index, snapshot field, display name, primary label, unit, decimal places.
MEASUREMENTS = (
    (1, "Power", "Total power", "Grid", "W", 0),
    (2, "L1/Power", "L1 power", "Grid", "W", 0),
    (3, "L2/Power", "L2 power", "Grid", "W", 0),
    (4, "L3/Power", "L3 power", "Grid", "W", 0),
    (7, "Frequency", "Grid frequency", "AC", "Hz", 2),
)
ENERGY = {5: "Imported energy", 6: "Exported energy", 8: "Balance (+Imp / -Exp)"}

# Translate the display strings only. Period keys and state codes are stable.
UKRAINIAN = {
    "Energy period": "Період обліку",
    "Today": "Сьогодні",
    "Yesterday": "Учора",
    "This week": "Цей тиждень",
    "This month": "Цей місяць",
    "This year": "Цей рік",
    "All time": "За весь час",
    "Total power": "Загальна потужність",
    "L1 power": "Потужність L1",
    "L2 power": "Потужність L2",
    "L3 power": "Потужність L3",
    "Grid": "Мережа",
    "Grid frequency": "Частота мережі",
    "Imported energy": "Отримано",
    "Exported energy": "Віддано",
    "Balance (+Imp / -Exp)": "Баланс (+імп / −екс)",
    "Import": "Імпорт",
    "Export": "Експорт",
    "No net flow": "Без обміну",
    "Energy history": "Історія обліку",
    "Period": "Період",
    "No data": "Немає даних",
    "Meter": "Лічильник",
    "Status": "Стан",
    "Waiting": "Очікування",
    "Online": "Онлайн",
    "Partial": "Частково",
    "Offline": "Офлайн",
    "Inverter offline": "Інвертор офлайн",
    "Read error": "Помилка читання",
    "Identifying": "Визначення",
    "Model mismatch": "Інша модель",
    "Unavailable": "Недоступно",
    "Meter online": "Лічильник онлайн",
    "Meter partial": "Неповні дані",
}


def _language(code):
    if isinstance(code, str) and code.lower().replace("_", "-").split("-")[0] == "uk":
        return "uk"
    return "en"


def _day(stamp, language):
    if language == "uk":
        return stamp.strftime("%d.%m")
    return f"{stamp.day} {MONTHS[stamp.month - 1]}"


def _coverage(first, last, period, language):
    # Fit the GX column beside the discrete value. Yesterday ends at the
    # local midnight boundary, never at today's latest observation.
    start = f"{_day(first, language)} {first:%H:%M}"
    if period == "Yesterday":
        return f"{start}–24:00"
    if first.date() != last.date():
        return f"{start}–{_day(last, language)}"
    if (last.hour, last.minute) <= (first.hour, first.minute):
        return f"З {start}" if language == "uk" else f"Since {start}"
    return f"{start}–{last:%H:%M}"


def _input_value(index, value):
    # The VRM dashboard drops the entire channel on a null Value. Its name,
    # type and units won't be sent again on a period change. Keep a numeric
    # placeholder only on hidden, invalid VRM inputs. SIGNED is local-only.
    if value is None and index not in SIGNED:
        return 0
    return value


def _remote_rows(items):
    """Dynamic fields for the ten VRM rows, including hidden placeholders."""
    fields = ("Value", "Status", "Settings/PrimaryLabel", "Settings/ShowUIInput")
    rows = {}
    for path, item in items.items():
        if path.startswith("/GenericInput/"):
            _, _, index, field = path.split("/", 3)
            if int(index) not in SIGNED and field in fields:
                rows[path] = item
    return rows


def _selector_options(service):
    # Older velib versions without grouped reads retain the normal selector.
    root = getattr(service, "root", None)
    if not hasattr(root, "GetItems"):
        return {}

    try:
        import dbus.service
        from ve_utils import unwrap_dbus_value
        from vedbus import VeDbusItemExport
    except ImportError:
        return {}

    class PeriodItem(VeDbusItemExport):
        @dbus.service.method(
            "com.victronenergy.BusItem", in_signature="v", out_signature="i"
        )
        def SetValue(self, value):
            period = unwrap_dbus_value(value)
            if not valid_period(period):
                return 2
            if period != self.local_get_value():
                return super().SetValue(value)

            # velib skips the change callback on identical writes. A VRM
            # retry can mean it missed the previous update. Echo one consistent
            # view without a fake period transition, disk write or meter poll.
            items = root.GetItems()
            dim = SELECTOR + "Dimming"
            root.ItemsChanged({dim: items[dim], **_remote_rows(items)})
            return 0

    return {"itemtype": PeriodItem}


class MeterIndicators:
    def __init__(self, service, instance, energy=None, *, language=None):
        self._service = service
        self._energy = energy if energy is not None else MeterEnergy()
        self._snapshot = {"State": "waiting"}
        self._language = _language(language)
        self._static_labels = {}
        # Keep the selector available even when the meter is offline.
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

        self._add_selector()
        self._add_input(
            0,
            "Meter",
            "Status",
            STATE_CODES["waiting"] if self._energy.period == 0 else None,
            labels=list(STATES.values()),
        )
        for index, _, name, label, unit, decimals in MEASUREMENTS:
            self._add_input(index, name, label, unit=unit, decimals=decimals)
        for index, name in ENERGY.items():
            self._add_input(
                index, name, PERIODS[self._energy.period], unit="kWh", decimals=2
            )
        self._add_input(9, "Energy history", "Period", labels=HISTORY_LABELS)
        service.register()

    def _translate(self, text):
        if self._language == "en":
            return text
        if isinstance(text, list):
            return [UKRAINIAN.get(label, label) for label in text]
        return UKRAINIAN.get(text, text)

    def _add_label(self, path, text):
        self._static_labels[path] = text
        self._service.add_path(path, self._translate(text), writeable=False)

    def set_language(self, code):
        language = _language(code)
        if language != self._language:
            self._language = language
            self._refresh(relabel=True)

    def _add_selector(self):
        self._add_label(SELECTOR + "Name", "Energy period")
        self._add_label(SELECTOR + "Settings/CustomName", "Energy period")
        self._add_label(SELECTOR + "Settings/Labels", list(PERIODS))
        for suffix, value in {
            "Status": 0,
            "State": 0,
            "Settings/Group": GROUP,
            "Settings/Type": DROPDOWN,
            "Settings/ValidTypes": 1 << DROPDOWN,
            "Settings/Adjustable": 0,
            "Settings/ShowUIControl": LOCAL_AND_REMOTE,
        }.items():
            self._service.add_path(SELECTOR + suffix, value, writeable=False)
        # Victron dropdowns use Dimming for the selected zero-based label index.
        self._service.add_path(
            SELECTOR + "Dimming",
            self._energy.period,
            writeable=True,
            onchangecallback=self._change_period,
            **_selector_options(self._service),
        )

    def _change_period(self, path, value):
        if not self._energy.select(value):
            return False
        self._refresh(period_selected=True)
        return True

    def _add_input(
        self, index, name, label, value=None, *, unit=None, decimals=0, labels=None
    ):
        if index in SIGNED:
            self._add_input(
                index + REMOTE_OFFSET, name, label, unit=unit, decimals=decimals
            )
        kind = int(labels is None)  # Discrete or numeric without a range
        root = f"/GenericInput/{index}/"
        self._add_label(root + "Name", name)
        self._add_label(root + "Settings/CustomName", name)
        if labels is not None:
            self._add_label(root + "Settings/Labels", labels)
        else:
            self._service.add_path(root + "Settings/Unit", unit, writeable=False)
            self._service.add_path(
                root + "Settings/Decimals", decimals, writeable=False
            )
        for suffix, initial in {
            "Settings/Group": GROUP,
            "Settings/PrimaryLabel": self._translate(label),
            "Settings/Type": kind,
            "Settings/ValidTypes": 1 << kind,
            "Settings/ShowUIInput": LOCAL_AND_REMOTE if value is not None else 0,
            "Value": _input_value(index, value),
            "Status": int(value is None),
        }.items():
            self._service.add_path(root + suffix, initial, writeable=False)

    @staticmethod
    def _show(paths, index, value, visibility=LOCAL_AND_REMOTE):
        root = f"/GenericInput/{index}/"
        if value is None:
            paths[root + "Settings/ShowUIInput"] = 0
        paths[root + "Status"] = int(value is None)
        paths[root + "Value"] = _input_value(index, value)
        if value is not None:
            paths[root + "Settings/ShowUIInput"] = visibility

    def _measurement(self, paths, index, label, value):
        # GUI-v2 and VRM render labels differently. Keep numeric values identical.
        label = self._translate(label)
        if index in SIGNED:
            remote = index + REMOTE_OFFSET
            exporting = value is not None and value < 0
            # VRM shows markup literally. The star renders green on macOS
            # and has a text glyph in Remote Console, unlike the green circle.
            paths[f"/GenericInput/{remote}/Settings/PrimaryLabel"] = (
                f"✳️ {label}" if exporting else label
            )
            self._show(paths, remote, value, REMOTE)
            if exporting:
                label = f'<font color="#69c65e">• {label}</font>'
            self._show(paths, index, value, LOCAL)
        else:
            self._show(paths, index, value)
        paths[f"/GenericInput/{index}/Settings/PrimaryLabel"] = label

    def _publish_energy(self, paths):
        summary = self._energy.summary()
        reading = summary.reading
        label = PERIODS[self._energy.period]
        for index, value in (
            (5, reading.imported),
            (6, reading.exported),
            (8, reading.balance),
        ):
            self._measurement(paths, index, label, value)
        online = self._snapshot["State"] in ("online", "partial")
        history = None
        if reading.partial:
            history = 1
            label = _coverage(summary.first, summary.last, label, self._language)
        elif reading.balance is None and (online or self._energy.period != 0):
            history = 0
            if summary.missing_day:
                label = _day(summary.missing_day, self._language)
        paths["/GenericInput/9/Settings/PrimaryLabel"] = self._translate(label)
        self._show(paths, 9, history)

    def publish(self, snapshot):
        self._snapshot = snapshot
        self._energy.observe(snapshot)
        self._refresh()

    def _refresh(self, *, relabel=False, period_selected=False):
        # Only Today includes instantaneous readings. Repaint both interfaces
        # on a selection change without sampling the meter a second time.
        snapshot = self._snapshot
        state = snapshot["State"]
        live = self._energy.period == 0
        available = live and state in ("online", "partial")
        # Two columns of five must include the selector and partial history.
        # Keep the status channel valid even when its text shares the Hz card.
        combined = available and snapshot["Frequency"] is not None
        with self._service as paths:
            if relabel:
                for path, text in self._static_labels.items():
                    paths[path] = self._translate(text)
                paths["/GenericInput/0/Settings/PrimaryLabel"] = self._translate(
                    "Status"
                )
            code = STATE_CODES.get(state, STATE_CODES["unavailable"])
            self._show(
                paths, 0, code if live else None, 0 if combined else LOCAL_AND_REMOTE
            )
            for index, field, _, label, *_ in MEASUREMENTS:
                value = snapshot[field] if available else None
                if field == "Frequency" and combined:
                    label = f"Meter {state}"
                if field.endswith("Power") and value is not None:
                    value = -value
                    label = "Import" if value > 0 else "Export"
                    if value == 0:
                        label = "No net flow"
                self._measurement(paths, index, label, value)
            self._publish_energy(paths)
            # velib has applied the new values but hasn't flushed the batch
            # yet. Include unchanged rows in case VRM missed the previous
            # selection. Regular samples still publish only differences.
            if period_selected and hasattr(paths, "changes"):
                root = getattr(self._service, "root", None)
                if hasattr(root, "GetItems"):
                    paths.changes.update(_remote_rows(root.GetItems()))
