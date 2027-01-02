"""Read-only Huawei Smart Meter indicators for the current GX day."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from .telemetry import Row
from . import __version__
from .meter_energy import MeterEnergy

if TYPE_CHECKING:
    from vedbus import VeDbusService

Label = str | list[str]
SERVICE_NAME = "com.victronenergy.switch.huawei_smart_meter"
GROUP = "Huawei Smart Meter"
# Victron virtual switch product and ShowUIInput flags for local and remote UIs.
PRODUCT_ID = 0xC069
LOCAL, REMOTE = 0x02, 0x04
LOCAL_AND_REMOTE = LOCAL | REMOTE
REMOTE_OFFSET = 10
SIGNED = (1, 2, 3, 4, 8)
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
    "Today": "Сьогодні",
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


def gui_language(code: object) -> str:
    if isinstance(code, str) and code.lower().replace("_", "-").split("-")[0] == "uk":
        return "uk"
    return "en"


def _day(stamp: datetime, language: str) -> str:
    if language == "uk":
        return stamp.strftime("%d.%m")
    return f"{stamp.day} {MONTHS[stamp.month - 1]}"


def _coverage(first: datetime, last: datetime, language: str) -> str:
    start = f"{_day(first, language)} {first:%H:%M}"
    if (last.hour, last.minute) <= (first.hour, first.minute):
        return f"З {start}" if language == "uk" else f"Since {start}"
    return f"{start}–{last:%H:%M}"


def _input_value(index: int, value: float | None) -> float | None:
    # The VRM dashboard drops the entire channel on a null Value. Its name,
    # type and units won't be sent again on recovery. Keep a numeric
    # placeholder only on hidden, invalid VRM inputs. SIGNED is local-only.
    if value is None and index not in SIGNED:
        return 0
    return value


class MeterIndicators:
    def __init__(
        self,
        service: VeDbusService,
        instance: int,
        energy: MeterEnergy | None = None,
        *,
        language: str | None = None,
    ) -> None:
        self._service = service
        self._energy = energy if energy is not None else MeterEnergy()
        self._snapshot: Row = {"State": "waiting"}
        self._language = gui_language(language)
        self._static_labels: dict[str, Label] = {}
        # Ignore a legacy selection without rewriting saved daily openings.
        self._energy.period = 0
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

        self._add_input(
            0,
            "Meter",
            "Status",
            STATE_CODES["waiting"],
            labels=list(STATES.values()),
        )
        for index, _, name, label, unit, decimals in MEASUREMENTS:
            self._add_input(index, name, label, unit=unit, decimals=decimals)
        for index, name in ENERGY.items():
            self._add_input(index, name, "Today", unit="kWh", decimals=2)
        self._add_input(9, "Energy history", "Period", labels=HISTORY_LABELS)
        service.register()

    def _translate(self, text: Label) -> Label:
        if self._language == "en":
            return text
        if isinstance(text, list):
            return [UKRAINIAN.get(label, label) for label in text]
        return UKRAINIAN.get(text, text)

    def _add_label(self, path: str, text: Label) -> None:
        self._static_labels[path] = text
        self._service.add_path(path, self._translate(text), writeable=False)

    def set_language(self, code: str | None) -> None:
        language = gui_language(code)
        if language != self._language:
            self._language = language
            self._refresh(relabel=True)

    def _add_input(
        self,
        index: int,
        name: str,
        label: str,
        value: float | None = None,
        *,
        unit: str | None = None,
        decimals: int | None = 0,
        labels: list[str] | None = None,
    ) -> None:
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
    def _show(
        paths: VeDbusService,
        index: int,
        value: float | None,
        visibility: int = LOCAL_AND_REMOTE,
    ) -> None:
        root = f"/GenericInput/{index}/"
        if value is None:
            paths[root + "Settings/ShowUIInput"] = 0
        paths[root + "Status"] = int(value is None)
        paths[root + "Value"] = _input_value(index, value)
        if value is not None:
            paths[root + "Settings/ShowUIInput"] = visibility

    def _measurement(
        self, paths: VeDbusService, index: int, label: str, value: float | None
    ) -> None:
        # GUI-v2 and VRM render labels differently. Keep numeric values identical.
        translated = self._translate(label)
        assert isinstance(translated, str)
        label = translated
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

    def _publish_energy(self, paths: VeDbusService) -> None:
        summary = self._energy.summary()
        reading = summary.reading
        label = "Today"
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
            assert summary.first is not None and summary.last is not None
            label = _coverage(summary.first, summary.last, self._language)
        elif reading.balance is None and online:
            history = 0
        paths["/GenericInput/9/Settings/PrimaryLabel"] = self._translate(label)
        self._show(paths, 9, history)

    def publish(self, snapshot: Row) -> None:
        self._snapshot = snapshot
        self._energy.observe(snapshot)
        self._refresh()

    def _refresh(self, *, relabel: bool = False) -> None:
        snapshot = self._snapshot
        state = snapshot["State"]
        available = state in ("online", "partial")
        # Keep the measurements and partial history in two columns of five.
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
            self._show(paths, 0, code, 0 if combined else LOCAL_AND_REMOTE)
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
