"""Check display units without importing D-Bus, Modbus or the service."""

from dbus_huaweisun2000_pvinverter.formatters import FORMATTERS


def test_format_wh():
    assert FORMATTERS["wh"]("", None) is None
    assert FORMATTERS["wh"]("", 12.34) == "12.3 Wh"


def test_format_kwh():
    assert FORMATTERS["kwh"](None, 123.456) == "123.46 kWh"
    assert FORMATTERS["kwh"](None, 0) == "0 kWh"
    assert FORMATTERS["kwh"](None, None) is None


def test_format_a():
    assert FORMATTERS["a"](None, 12.3456) == "12.3 A"
    assert FORMATTERS["a"](None, 0) == "0 A"
    assert FORMATTERS["a"](None, None) is None


def test_format_w():
    assert FORMATTERS["w"](None, 1234.56) == "1234.6 W"
    assert FORMATTERS["w"](None, 0) == "0 W"
    assert FORMATTERS["w"](None, None) is None


def test_format_v():
    assert FORMATTERS["v"](None, 230.123) == "230.1 V"
    assert FORMATTERS["v"](None, 0) == "0 V"
    assert FORMATTERS["v"](None, None) is None


def test_format_hz():
    assert FORMATTERS["hz"](None, 50) == "50.0000Hz"
    assert FORMATTERS["hz"](None, 50.123456) == "50.1235Hz"
    assert FORMATTERS["hz"](None, None) is None


def test_format_n():
    assert FORMATTERS["n"](None, 42) == "42"

    class Obj:
        def __str__(self):
            return "obj"

    assert FORMATTERS["n"](None, Obj()) == "obj"
