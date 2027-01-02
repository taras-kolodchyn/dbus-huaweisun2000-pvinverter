"""Run inside a network-isolated container. Only the paired sockets are used."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from simulate_dongle_timers import CUT, compare  # noqa: E402
from simulate_telemetry_faults import CASES, run, balance_matrix  # noqa: E402
from simulate_smart_dongle import LAB_SERIAL, private_dongle  # noqa: E402
from simulate_dbus_power_limit import PowerLimitModel, Supply, DIAG, LIMIT  # noqa: E402


class EvidenceTests(unittest.TestCase):
    def test_all_timer_hypotheses(self):
        rows = compare()
        self.assertEqual(len(rows), 120)
        for r in rows:
            with self.subTest(case=r["case"], mode=r["mode"], ttl=r["ttl_s"]):
                ttl = r["ttl_s"]
                case = r["case"]
                long_loss = case in ("ethernet-loss", "dongle-restart", "cerbo-loss")
                silent = case in ("silent-open", "cerbo-loss")
                expires = {
                    "write": ttl,
                    "read": CUT - 1 + ttl if silent or long_loss else None,
                    "disconnect": CUT + ttl if long_loss else None,
                    "retain": None,
                }[r["mode"]]
                self.assertEqual(r["writes"], 1)
                self.assertEqual(r["expires_s"], expires)
                if silent:
                    self.assertEqual(r["last_read_s"], CUT - 1)
                    self.assertIsNone(r["observed_s"])
                elif long_loss:
                    down = ttl + (2 if case == "ethernet-loss" else 3)
                    self.assertEqual(r["failed_reads"], down)
                    self.assertEqual(r["reconnect_s"], CUT + down)
                    self.assertEqual(r["observed_s"], CUT + down if expires else None)
                else:
                    self.assertEqual(r["observed_s"], expires)

    def test_disconnect_clock_is_not_reset_by_overlapping_outages(self):
        with private_dongle(timer_mode="disconnect") as d:
            d.write(40126, 6000)
            d.advance()
            d.inject("outage", 7)
            for _ in range(5):
                d.advance()
            d.inject("outage", 7)
            for _ in range(5):
                self.assertEqual(d.snapshot()["limit_w"], 6000)
                d.advance()
            self.assertEqual(d.snapshot()["limit_w"], 30000)

    def test_read_of_another_register_extends_read_timer_only(self):
        for mode, expected in (("write", 30000), ("read", 9000)):
            with private_dongle(timer_mode=mode) as d:
                d.write(40126, 9000)
                for _ in range(10):
                    d.advance()
                    self.assertEqual(d.read(30015), LAB_SERIAL)
                self.assertEqual(d.read(40126), expected)
                for _ in range(10):
                    d.advance()
                self.assertEqual(d.read(40126), 30000)

    def test_identity_change_with_identical_power_and_limit_blocks_pending_call(self):
        m = PowerLimitModel(source_policy=True, dongle_guard=True, device_ttl=90)
        with m.loopback() as d:
            m.step(supply=Supply(0, 1, 1, True, grid_w=9000))
            self.assertTrue(m.request(9000))
            d.inject("replace-device", LAB_SERIAL + 1)
            self.assertRaises(OSError, d.write, 30015, LAB_SERIAL)
            m.step(supply=Supply(1, 1, 1, True, grid_w=9000))
            d.inject("replace-device", LAB_SERIAL)
            m.step(supply=Supply(2, 2, 0, True))
            self.assertEqual(m.paths[DIAG + "State"], "identity-mismatch")
            self.assertIsNone(m.paths[LIMIT])
            self.assertFalse(m.request(0))
            self.assertEqual(d.snapshot()["accepted"], 0)

    def test_balance_matrix(self):
        matrix = balance_matrix()
        self.assertEqual(len(matrix), 48)
        for r in matrix:
            with self.subTest(
                case=r["scenario"],
                gradient=r["gradient"],
                mode=r["mode"],
                position=r["position"],
            ):
                rows = r["rows"]
                # 7 kW remaining load plus 4 kW CCL minus 2.4 kW DC solar.
                cap = 7000 + 4000 - 2400
                expected = [(1, 9000)]
                if r["scenario"] == "healthy":
                    self.assertTrue(all(x["evidence"] == "valid" for x in rows))
                    expected.append((11, cap))
                else:
                    self.assertNotEqual(rows[8]["evidence"], "valid")
                    self.assertEqual(rows[26]["state"], "grid-handoff")
                    expected.extend([(8, 0), (26, cap)])
                self.assertEqual(
                    [
                        (x["t"], x["command_w"])
                        for x in rows
                        if x["command_w"] is not None
                    ],
                    expected,
                )
                self.assertEqual(r["accepted"], len(expected))

    def test_telemetry_matrix(self):
        for name in CASES:
            for g in (0.5, 5):
                with self.subTest(name=name, gradient=g):
                    r = run(name, g)
                    rows = r["rows"]
                    commands = [
                        (x["t"], x["command_w"])
                        for x in rows
                        if x["command_w"] is not None
                    ]
                    self.assertEqual(r["accepted"], len(commands))
                    expected = [(1, 9000)]
                    if name == "replacement":
                        self.assertEqual(rows[10]["state"], "identity-mismatch")
                        self.assertIsNone(rows[10]["power_w"])
                    elif name == "rising-ac":
                        self.assertEqual(rows[10]["state"], "ac-rising")
                        self.assertEqual(rows[10]["limit_w"], 9000)
                        self.assertGreater(rows[10]["power_w"], 9000)
                    elif name == "bms-zero":
                        expected.append((8, 6000))
                    elif name != "healthy":
                        self.assertNotEqual(rows[8]["evidence"], "valid")
                        self.assertEqual(rows[26]["state"], "grid-handoff")
                        expected.extend([(8, 0), (26, 9000)])
                    self.assertEqual(commands, expected)


if __name__ == "__main__":
    unittest.main()
