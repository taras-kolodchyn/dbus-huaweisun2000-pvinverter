"""Run in an offline container with loopback, no host hardware or D-Bus."""

import io
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from simulate_smart_dongle import _receive, private_dongle  # noqa: E402
from simulate_dbus_power_limit import DIAG, LIMIT, PowerLimitModel  # noqa: E402
from simulate_dongle_faults import simulate  # noqa: E402


class DongleTest(unittest.TestCase):
    def test_timed_ess_reconciliation_matches_memory_over_private_tcp(self):
        from contextlib import closing
        from ess_dongle import CASES, TimedDongle

        def run(policy, case, loopback):
            with closing(
                TimedDongle(policy, case, loopback=loopback, trace=True)
            ) as lab:
                for second in (2, 6, 19):
                    lab.advance(second * 1000)
                    lab.request(9000 if second < 19 else 0)
                lab.advance(110000)
                return lab.summary(), lab.trace, lab.device.writes

        for policy in ("adaptive", "adaptive-blocks"):
            for case in CASES:
                with self.subTest(case=case, policy=policy):
                    self.assertEqual(run(policy, case, True), run(policy, case, False))

    def test_rejected_fc03_block_cannot_publish_partial_feedback(self):
        from contextlib import closing
        from ess_dongle import TimedDongle

        for loopback in (False, True):
            with closing(TimedDongle("adaptive-blocks", loopback=loopback)) as lab:
                lab.device.registers.inject("missing-limit", 60)
                lab.advance(6000)
                self.assertEqual(lab.state, "invalid-reply")
                self.assertIsNone(lab.observed)
                self.assertEqual(lab.summary()["busy_ms"], 800)
                self.assertFalse(lab.request(0))
                self.assertEqual(lab.device.writes, [])

    def test_latency_clock_matches_private_tcp_across_reconnections(self):
        from simulate_dongle_latency import CASES, simulate as timed

        for case in CASES:
            for priority in (False, True):
                with self.subTest(case=case, priority=priority):
                    expected = timed(case, priority=priority, trace=True)
                    actual = timed(case, priority=priority, trace=True, loopback=True)
                    self.assertEqual(actual, expected)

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

    def test_faults_are_bounded_and_atomic(self):
        with private_dongle() as d:
            before = d.snapshot()
            for event, value in (
                ("outage", False),
                ("freeze-ac", 0),
                ("external-limit", 30001),
                ("outage", -1),
                ("unknown", 1),
                ("inverter-restart", 1.5),
            ):
                with self.assertRaises(ValueError):
                    d.inject(event, value)
                self.assertEqual(d.snapshot(), before)
            d.inject("missing-limit", 1)
            self.assertEqual(d.read(32080), 12000)
            with self.assertRaisesRegex(OSError, "exception 4"):
                d.read(40126)
            d.advance()
            self.assertEqual(d.read(40126), 30000)
            d.inject("outage", 2)
            for _ in range(2):
                with self.assertRaises(ConnectionError):
                    d.write(40126, 0)
                d.advance()
            self.assertEqual(d.snapshot(), before)
            self.assertEqual(d.read(40126), 30000)

    def test_ack_loss_is_not_a_retry_trigger(self):
        for name in ("lost-ack", "lost-ack-outage"):
            run = simulate(name, trace=True)
            rows = run["trace"]
            self.assertEqual(rows[1]["result"], "lost-ack")
            self.assertEqual(rows[2]["device_w"], 9000)
            self.assertEqual(rows[7]["readback_w"], 9000)
            self.assertEqual(run["attempts"], run["accepted"])
            self.assertEqual(run["renewals"], run["attempts"] - 1)
            self.assertTrue(all(r["command_w"] is None for r in rows[2:36]))

    def test_rejection_or_uncertain_renewal_stops_future_commands(self):
        for name, reason, attempts, accepted in (
            ("refused", "write-refused", 1, 0),
            ("late-readback", "conflict", 1, 1),
            ("lost-renewal", "unknown-renewal", 2, 2),
            ("refused-renewal", "write-refused", 2, 1),
        ):
            run = simulate(name, trace=True)
            self.assertEqual(
                (run["reason"], run["attempts"], run["accepted"]),
                (reason, attempts, accepted),
            )
            self.assertTrue(
                all(r["command_w"] is None for r in run["trace"][run["block_s"] + 1 :])
            )

    def test_no_progress_stops_renewals_but_delayed_motion_does_not(self):
        for gradient in (0.5, 5):
            for case in ("no-ac-response", "partial-stall", "flapping-stalled"):
                run = simulate(case, gradient=gradient, trace=True)
                self.assertEqual(run["reason"], "ac-stalled")
                self.assertEqual(run["attempts"], 1)
                blocked = run["trace"][run["block_s"]]
                self.assertEqual(blocked["readback_w"], 9000)
                self.assertGreater(blocked["ac_w"], 9000)
                self.assertEqual(run["trace"][91]["device_w"], 30000)
            delayed = simulate("delayed-ac", gradient=gradient)
            self.assertIsNone(delayed["reason"])
            self.assertEqual(delayed["final_ac_w"], 9000)

    def test_external_controller_is_not_overwritten(self):
        for case, limit, t in (
            ("external-cut", 4000, 8),
            ("external-rise", 11000, 8),
            ("external-offline", 4000, 14),
        ):
            run = simulate(case, trace=True)
            self.assertEqual(run["trace"][t]["readback_w"], limit)
            self.assertEqual((run["block_s"], run["reason"]), (t, "conflict"))
            self.assertEqual(run["accepted"], 1)

    def test_restart_and_retention_are_distinct(self):
        for case in (
            "dongle-restart",
            "inverter-restart",
            "inverter-retained",
            "partial-read",
        ):
            run = simulate(case, trace=True)
            rows = run["trace"]
            for row in rows[8:13]:
                for key in ("readback_w", "ac_w", "command_w"):
                    self.assertIsNone(row[key])
                self.assertEqual(row["device_ac_w"] == 0, case.startswith("inverter"))
            if case == "inverter-restart":
                self.assertEqual(rows[13]["readback_w"], 30000)
                self.assertEqual(run["reason"], "conflict")
                self.assertEqual(run["attempts"], 1)
            else:
                self.assertEqual(rows[13]["state"], "checking")
                self.assertEqual(rows[13]["readback_w"], 9000)
                self.assertIsNone(rows[14]["command_w"])
                self.assertIsNone(run["reason"])

    def test_expiry_during_outage_precedes_verified_recovery(self):
        rows = simulate("timer-offline", trace=True)["trace"]
        self.assertEqual(rows[90]["device_w"], 9000)
        self.assertEqual(rows[91]["device_w"], 30000)
        self.assertIsNone(rows[91]["readback_w"])
        self.assertEqual(rows[94]["state"], "checking")
        self.assertEqual(rows[95]["command_w"], 9000)
        self.assertEqual(simulate("timer-offline", ttl=30)["reason"], "conflict")

    def test_flapping_does_not_send_on_each_reconnection(self):
        old = simulate("flapping", guarded=False)
        run = simulate("flapping", trace=True)
        self.assertEqual((old["attempts"], run["attempts"]), (37, 7))
        self.assertEqual(run["offline_s"], 72)
        for row in run["trace"][2:]:
            self.assertEqual(row["device_w"], 9000)
            if row["state"] in ("offline", "checking"):
                self.assertIsNone(row["command_w"])

    def test_stale_gx_and_generator_do_not_restore_grid_limit(self):
        rows = simulate("stale-gx", trace=True)["trace"]
        self.assertEqual(rows[8]["command_w"], 0)
        self.assertTrue(all(r["source"] == "unknown" for r in rows[8:30]))
        self.assertTrue(all(r["command_w"] in (None, 0) for r in rows[8:41]))
        self.assertEqual(rows[41]["command_w"], 9000)
        rows = simulate("generator-outage", trace=True)["trace"]
        self.assertEqual(rows[14]["command_w"], 0)
        self.assertTrue(all(r["command_w"] in (None, 0) for r in rows[8:]))
        self.assertEqual(rows[-1]["ac_w"], 0)


if __name__ == "__main__":
    unittest.main()
