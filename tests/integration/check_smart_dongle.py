"""Run in an offline container with loopback, no host hardware or D-Bus."""

import io
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from simulate_smart_dongle import _receive, private_dongle  # noqa: E402
from simulate_dbus_power_limit import DIAG, LIMIT, PowerLimitModel  # noqa: E402


class DongleTest(unittest.TestCase):
    def test_controller_restart_keeps_the_emulated_dongle_and_restores_once(self):
        model = PowerLimitModel(ceiling=11000, retained_limit=True, device_ttl=90)
        with model.loopback():
            model.step()
            self.assertTrue(model.request(9000))
            model.step()
            model.step()
            self.assertEqual(model.paths[LIMIT], 9000)
            model.step(reboot=True)
            self.assertEqual(model.paths[DIAG + "State"], "reboot")
            self.assertIsNone(model.paths[LIMIT])
            self.assertFalse(model.request(5000))
            for state in ("checking", "restore", "restoring", "restored", "idle"):
                model.step()
                self.assertEqual(model.paths[DIAG + "State"], state)
            self.assertEqual(model.paths[DIAG + "CommandCount"], 2)
            self.assertEqual(model.paths[DIAG + "ConfirmedSecond"], 7)
            self.assertEqual(model.paths[DIAG + "FallbackState"], "on-time")
            self.assertEqual(model.paths[LIMIT], 11000)
        with self.assertRaises(RuntimeError):
            model.step()

    def test_defaults_and_timer_under_continuous_reads(self):
        with private_dongle(readback_delay=2) as d:
            keys = 30075, 40125, 40126, 42014, 42017, 42019, 32080
            self.assertEqual(
                [d.read(k) for k in keys], [30000, 1000, 30000, 1, 500, 10, 12000]
            )
            d.write(42019, 90)
            self.assertTrue(d.write(40126, 9000))
            self.assertEqual(d.read(40126), 30000)
            for second in range(1, 91):
                d.advance()
                expected = 30000 if second in (1, 90) else 9000
                self.assertEqual(d.read(40126), expected)
                self.assertEqual(d.read(32080), max(9000, 12000 - second * 150))
            self.assertEqual(d.read(42019), 90)

    def test_gating_percent_cap_and_renewal(self):
        with private_dongle(ceiling=11000) as d:
            d.write(42014, 0)
            for address, value in ((40125, 300), (40126, 7000)):
                with self.assertRaises(OSError):
                    d.write(address, value)
            d.write(42014, 1)
            d.write(42017, 5000)
            d.write(40125, 300)
            d.advance()
            self.assertEqual(d.read(32080), 9500)
            self.assertEqual(d.read(40126), 9000)
            d.write(40126, 0)
            for _ in range(5):
                d.advance()
            d.write(40126, 0)
            for _ in range(9):
                d.advance()
                self.assertEqual(d.read(40126), 0)
            self.assertEqual(d.read(32080), 0)
            d.advance()
            self.assertEqual(d.read(40126), 9000)
            d.write(40125, 1000)
            self.assertEqual(d.read(40126), 11000)

    def test_faults_and_retention(self):
        with private_dongle(retained_limit=True) as d:
            d.fail_next_write("refuse")
            with self.assertRaisesRegex(OSError, "exception 4"):
                d.write(40126, 8000)
            d.advance()
            self.assertEqual(d.read(40126), 30000)
            d.fail_next_write("lost-ack")
            with self.assertRaises(TimeoutError):
                d.write(40126, 7000)
            for _ in range(15):
                d.advance()
            self.assertEqual(d.read(40126), 7000)
            d.write(40126, 30000)
            d.advance()
            self.assertEqual(d.read(40126), 30000)

    def test_invalid_requests_are_atomic(self):
        with private_dongle(ceiling=11000) as d:
            for address, invalid in (
                (30075, 0),
                (32080, 100),
                (40125, 1001),
                (40126, 11001),
                (42014, 2),
                (42017, 0),
                (42019, 11),
            ):
                before = d.read(address)
                with self.assertRaises(OSError):
                    d.write(address, invalid)
                d.advance()
                self.assertEqual(d.read(address), before)
            for value in (True, -1, 1 << 32, 0.1):
                with self.assertRaises(ValueError):
                    d.write(40126, value)
            for pdu in (
                b"\x06",
                b"\x10",
                struct.pack(">BHH", 3, 40127, 1),
                struct.pack(">BHHBH", 16, 40126, 1, 2, 0),
                struct.pack(">BHHBI", 16, 40126, 2, 2, 1),
                struct.pack(">BHHBI", 16, 40126, 2, 4, 1)[:-1],
            ):
                with self.assertRaises(OSError):
                    d._exchange(pdu)
            d.advance()
            self.assertEqual(d.read(40126), 11000)

    def test_malformed_frames(self):
        for frame in (
            b"",
            struct.pack(">HHHB", 1, 1, 2, 1) + b"\x03",
            struct.pack(">HHHB", 1, 0, 2, 7) + b"\x03",
            struct.pack(">HHHB", 1, 0, 0, 1),
            struct.pack(">HHHB", 1, 0, 255, 1),
            struct.pack(">HHHB", 1, 0, 6, 1) + b"\x03",
        ):
            with self.assertRaises(ConnectionError):
                _receive(io.BytesIO(frame))

    def test_no_destination_configuration_or_device_access_after_close(self):
        with self.assertRaises(TypeError):
            with private_dongle(host="127.0.0.1"):
                self.fail()
        with private_dongle() as d:
            self.assertEqual(d.read(40126), 30000)
        with self.assertRaises(OSError):
            d.read(40126)


if __name__ == "__main__":
    unittest.main()
