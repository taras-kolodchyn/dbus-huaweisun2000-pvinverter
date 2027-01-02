import importlib.util
import io
import logging
import runpy
from pathlib import Path
import struct
import sys
from unittest.mock import MagicMock

import pytest

HELPER = Path(__file__).resolve().parents[1] / "tools" / "read_power_limits.py"
spec = importlib.util.spec_from_file_location("read_power_limits", HELPER)
limits = importlib.util.module_from_spec(spec)
spec.loader.exec_module(limits)


def frame(tx, pdu):
    return struct.pack(">HHHB", tx, 0, len(pdu) + 1, 7) + pdu


MODEL = frame(1, b"\x03\x1e" + b"SUN2000-TEST".ljust(30, b"\0"))
WATTS = frame(3, b"\x03\x04" + struct.pack(">I", 70000))


@pytest.fixture
def session(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(limits.time, "sleep", lambda _: None)
    conn = MagicMock()
    conn.__enter__.return_value = conn
    monkeypatch.setattr(limits.socket, "create_connection", lambda *a, **kw: conn)

    def run(data, status):
        stream = io.BytesIO(data)
        conn.recv.side_effect = lambda size: stream.read(min(size, 3))
        assert limits.probe("example.invalid", 502, 7) == status
        conn.__exit__.assert_called_once()
        return [
            struct.unpack(">HHHBBHH", call.args[0])
            for call in conn.sendall.call_args_list
        ]

    return run


def test_only_three_fc03_reads_and_correct_scaling(session, caplog):
    requests = session(MODEL + frame(2, b"\x03\x02\x02\xef") + WATTS, 0)
    assert requests == [
        (1, 0, 6, 7, 3, 30000, 15),
        (2, 0, 6, 7, 3, 40125, 1),
        (3, 0, 6, 7, 3, 40126, 2),
    ]
    assert "75.1 %" in caplog.text
    assert "70000 W" in caplog.text


def test_exception_does_not_skip_other_limit(session, caplog):
    session(MODEL + frame(2, b"\x83\x02") + WATTS, 2)
    assert "40125: FC03 exception 2" in caplog.text
    assert "70000 W" in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        frame(1, b"\x03\x1e" + b"Other".ljust(30)),
        frame(1, b"\x83\x02"),
        MODEL[:-1],
        frame(2, MODEL[7:]),
        frame(1, b"\x04" + MODEL[8:]),
        frame(1, b"\x03\x02\0\0"),
    ],
)
def test_unconfirmed_model_or_bad_frame_stops_reads(session, response):
    assert len(session(response, 1)) == 1


@pytest.mark.parametrize("raw", [1001, 0x7FFF, 0xFFFF])
def test_invalid_limits_are_flagged(session, caplog, raw):
    percent = frame(2, b"\x03\x02" + struct.pack(">H", raw))
    watts = frame(3, b"\x03\x04" + bytes.fromhex("ffffffff"))
    session(MODEL + percent + watts, 2)
    assert caplog.text.count("unavailable or outside") == 2


def test_connection_failure(monkeypatch, caplog):
    monkeypatch.setattr(
        limits.socket, "create_connection", MagicMock(side_effect=TimeoutError)
    )
    assert limits.probe("example.invalid", 502, 7) == 1
    assert "TCP connect" in caplog.text


def test_reset_during_read_leaves_support_unknown(monkeypatch, caplog):
    conn = MagicMock()
    conn.__enter__.return_value = conn
    conn.recv.side_effect = [MODEL[:7], MODEL[7:], ConnectionResetError()]
    monkeypatch.setattr(limits.socket, "create_connection", lambda *a, **kw: conn)
    monkeypatch.setattr(limits.time, "sleep", lambda _: None)
    assert limits.probe("example.invalid", 502, 7) == 1
    assert "40125: ConnectionResetError" in caplog.text
    assert "FC03 exception" not in caplog.text
    assert conn.sendall.call_count == 2


@pytest.mark.parametrize("args, port", [([], 502), (["--port", "1502"], 1502)])
def test_cli_passes_connection_settings_and_returns_probe_status(
    monkeypatch, args, port
):
    probe = MagicMock(return_value=2)
    monkeypatch.setattr(limits, "probe", probe)
    monkeypatch.setattr(
        sys, "argv", [str(HELPER), "--host", "192.0.2.10", "--unit", "1", *args]
    )
    assert limits.main() == 2
    probe.assert_called_once_with("192.0.2.10", port, 1)


@pytest.mark.parametrize(
    "unit, port", [("-1", "502"), ("248", "502"), ("1", "0"), ("1", "65536")]
)
def test_invalid_cli_settings_stop_before_connecting(monkeypatch, unit, port):
    probe = MagicMock()
    monkeypatch.setattr(limits, "probe", probe)
    monkeypatch.setattr(
        sys,
        "argv",
        [str(HELPER), "--host", "192.0.2.10", "--unit", unit, "--port", port],
    )
    with pytest.raises(SystemExit) as error:
        limits.main()
    assert error.value.code == 2
    probe.assert_not_called()


def test_model_register_is_not_a_limit():
    assert limits.describe(30000, b"SUN2000") is None


def test_cli_help_lists_connection_options(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [str(HELPER), "--help"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(HELPER), run_name="__main__")
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    for option in ("--host", "--port", "--unit"):
        assert option in help_text
