"""Huawei alarm words 32008–32010, least significant bit first."""

from dataclasses import dataclass

# Solar Inverter Modbus Interface Definitions, issue 05, pp. 82–84 (M3).
# Availability depends on the model and installed modules.
WORDS = (
    (
        2001,
        2002,
        2011,
        2012,
        2013,
        2021,
        2031,
        2032,
        2033,
        2034,
        2035,
        2036,
        2037,
        2038,
        2039,
        2040,
    ),
    (
        2051,
        2061,
        2062,
        2063,
        2064,
        2065,
        2066,
        61440,
        2067,
        2068,
        2070,
        2071,
        2072,
        2075,
        2077,
        2080,
    ),
    (
        2081,
        2085,
        2014,
        2086,
        2069,
        2082,
        2015,
        2087,
        2088,
        2089,
        2090,
        2091,
        2092,
        2003,
        2093,
        2094,
    ),
)
TEXT = {
    2001: ("PV voltage too high", "Зависока напруга стрінга"),
    2002: ("Arc detected on DC side", "Виявлено дугу на стороні DC"),
    2011: ("String polarity reversed", "Зворотна полярність стрінга"),
    2012: ("Reverse string current", "Зворотний струм стрінга"),
    2013: ("Unusual string output", "Аномальна потужність стрінга"),
    2021: ("Arc detector self-test failed", "Збій самоперевірки захисту від дуги"),
    2031: ("Phase short to earth", "Замикання фази на землю"),
    2032: ("Grid lost", "Мережа зникла"),
    2033: ("Grid voltage too low", "Низька напруга мережі"),
    2034: ("Grid voltage too high", "Висока напруга мережі"),
    2035: ("Unequal phase voltages", "Перекіс фазних напруг"),
    2036: ("Grid frequency too high", "Висока частота мережі"),
    2037: ("Grid frequency too low", "Низька частота мережі"),
    2038: ("Grid frequency fluctuating", "Нестабільна частота мережі"),
    2039: ("Excess AC current", "Перевищено вихідний струм"),
    2040: ("DC offset at output", "Висока постійна складова на виході"),
    2051: ("Residual current anomaly", "Аномальний струм витоку"),
    2061: ("Earthing fault", "Проблема заземлення"),
    2062: ("Low PV insulation resistance", "Низький опір ізоляції"),
    2063: ("Inverter too hot", "Перегрів інвертора"),
    2064: ("Inverter malfunction", "Несправність інвертора"),
    2065: (
        "Firmware update or compatibility issue",
        "Збій оновлення або несумісні версії",
    ),
    2066: ("License no longer valid", "Термін ліцензії минув"),
    61440: ("Monitoring module failure", "Збій модуля моніторингу"),
    2067: ("Power meter failure", "Збій лічильника"),
    2068: ("Battery issue", "Проблема батареї"),
    2070: ("Active island detection", "Активне виявлення острівного режиму"),
    2071: ("Passive island detection", "Пасивне виявлення острівного режиму"),
    2072: ("AC voltage spike", "Стрибок напруги AC"),
    2075: ("Peripheral connector short", "Замикання зовнішнього порту"),
    2077: ("Auxiliary output overloaded", "Перевантажено допоміжний вихід"),
    2080: ("Check PV module configuration", "Невідповідна конфігурація фотомодулів"),
    2081: ("Optimizer failure", "Збій оптимізатора"),
    2085: ("PID module issue", "Збій модуля PID"),
    2014: ("High PV voltage to earth", "Висока напруга стрінга відносно землі"),
    2086: ("External fan issue", "Збій зовнішнього вентилятора"),
    2069: ("Battery polarity reversed", "Зворотна полярність батареї"),
    2082: ("Grid transfer controller fault", "Збій контролера перемикання мережі"),
    2015: ("Missing PV string", "Втрачено стрінг"),
    2087: ("Internal fan issue", "Збій внутрішнього вентилятора"),
    2088: ("DC protection module issue", "Збій модуля захисту DC"),
    2089: ("EL module fault", "Збій модуля EL"),
    2090: ("Invalid active power command", "Некоректна команда активної потужності"),
    2091: (
        "Invalid reactive power command",
        "Некоректна команда реактивної потужності",
    ),
    2092: (
        "Current transformer wiring issue",
        "Помилка підключення трансформатора струму",
    ),
    2003: ("Latched DC arc alarm", "Зафіксована аварія дуги DC"),
    2093: ("DC switch fault", "Збій вимикача DC"),
    2094: (
        "Battery discharge capacity restricted",
        "Обмежена доступна ємність розряду батареї",
    ),
}


@dataclass(frozen=True)
class Alerts:
    words: tuple[int, int, int] | None
    fault: int | None
    timestamp: float

    def codes(self) -> list[str] | None:
        if self.words is None:
            return None
        result = []
        for ids, word in zip(WORDS, self.words, strict=True):
            for bit, code in enumerate(ids):
                if word & (1 << bit):
                    result.append(str(code))
        return result


def describe(codes: list[str] | None, fault: int | None, uk: bool) -> str:
    messages = list(codes or ())
    if fault and str(fault) not in messages:
        messages.insert(0, str(fault))
    if codes is None:
        messages.append("?")
    if fault is None:
        messages.append("32090?")
    unknown = ("Unknown alarm", "Невідоме попередження")
    parts = []
    for code in messages:
        if code.endswith("?"):
            label = ("Data unavailable", "Немає даних")
        else:
            label = TEXT.get(int(code) if code.isdigit() else -1, unknown)
        parts.append(f"{code} {label[uk]}")
    return " · ".join(parts) or ("Немає активних аварій" if uk else "No active alarms")
