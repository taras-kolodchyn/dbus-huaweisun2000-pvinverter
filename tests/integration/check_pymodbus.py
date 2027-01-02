"""Run separately from pytest: unit-test collection installs pymodbus stubs."""

import importlib.metadata
from pathlib import Path
import socketserver
import struct
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from dbus_huaweisun2000_pvinverter.connector_modbus import (  # noqa: E402
    ModbusDataCollector2000Delux,
)
from dbus_huaweisun2000_pvinverter.power_readiness import PowerProbe  # noqa: E402
from dbus_huaweisun2000_pvinverter.smart_meter import SmartMeterMonitor  # noqa: E402
from dbus_huaweisun2000_pvinverter.sun2000_modbus.inverter import (  # noqa: E402
    InvalidResponseError,
    Sun2000,
    UnsupportedRegisterError,
)
from dbus_huaweisun2000_pvinverter.sun2000_modbus.registers import (  # noqa: E402
    InverterEquipmentRegister,
)

REGISTERS = dict.fromkeys(range(32008, 32091), 0)
REGISTERS.update({32069: 2300, 32081: 5800, 32089: 512, 30075: 0, 30076: 30000})
REGISTERS.update({32106: 0, 32107: 460, 32114: 0, 32115: 120})
REGISTERS.update(dict.fromkeys(range(37100, 37139), 0))
REGISTERS.update({37100: 1, 37113: 65535, 37114: 65036, 37125: 1, 37138: 1})
REGISTERS.update(
    {
        40125: 1000,
        40126: 0,
        40127: 30000,
        42014: 0,
        42017: 0,
        42018: 500,
        42019: 0,
        42020: 90,
        42143: 0,
    }
)


class RegisterServer(socketserver.BaseRequestHandler):
    def receive(self, count):
        data = b""
        while len(data) < count:
            chunk = self.request.recv(count - len(data))
            if not chunk:
                return None
            data += chunk
        return data

    def handle(self):
        self.request.settimeout(5)
        while True:
            header = self.receive(7)
            if header is None:
                return
            transaction, protocol, length, unit = struct.unpack(">HHHB", header)
            payload = self.receive(length - 1)
            if payload is None:
                return
            self.server.functions.append(payload[0])
            function, address, count = struct.unpack(">BHH", payload)
            values = getattr(self.server, "registers", REGISTERS)
            if protocol != 0 or unit not in (0, 7) or function != 3:
                response = bytes([function | 0x80, 3])
            elif any(address + i not in values for i in range(count)):
                response = bytes([function | 0x80, 2])
            else:
                response = bytes([function, count * 2]) + b"".join(
                    struct.pack(">H", values[address + i]) for i in range(count)
                )
            fault = getattr(self.server, "fault", None)
            if fault == "late":
                transaction = (transaction - 1) & 0xFFFF
            elif fault == "protocol":
                protocol = 1
            elif fault == "wrong_unit":
                unit = 7
            elif fault == "short":
                response = bytes([function, 2, 0, 1])
            elif fault == "wrong_function":
                response = bytes([4]) + response[1:]
            elif fault == "foreign_error":
                transaction = (transaction + 1) & 0xFFFF
                response = bytes([0x83, 2])
            self.request.sendall(
                struct.pack(">HHHB", transaction, protocol, len(response) + 1, unit)
                + response
            )


class RealPymodbusTest(unittest.TestCase):
    def test_driver_reads_and_handles_exceptions_over_real_tcp(self):
        with socketserver.ThreadingTCPServer(
            ("127.0.0.1", 0), RegisterServer
        ) as server:
            server.functions = []
            server.daemon_threads = True
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            driver = None
            try:
                driver = Sun2000(
                    host="127.0.0.1",
                    port=server.server_address[1],
                    modbus_unit=7,
                    wait=0,
                    timeout=2,
                    retries=1,
                )
                self.assertTrue(driver.connect())
                self.assertEqual(
                    driver.read(InverterEquipmentRegister.ActivePower), 5800
                )
                self.assertEqual(
                    driver.read(InverterEquipmentRegister.PhaseAVoltage), 230.0
                )
                self.assertEqual(
                    driver.read_range(32080, quantity=2), b"\x00\x00\x16\xa8"
                )
                meter = SmartMeterMonitor(driver.read_range)
                self.assertEqual(meter.poll()["Power"], -500)
                probe = PowerProbe(driver.read_range, clock=lambda: now)
                for now in range(0, 31, 5):
                    result = probe.poll(30000)
                self.assertEqual(result["R45086/Status"], "unsupported")
                self.assertEqual(result["R42017/Value"], 0.5)
                self.assertEqual(result["R40126/Value"], 30000)
                self.assertEqual(result["R42143/Value"], 0)
                self.assertIn("expiry-over-60s", result["Reasons"])
                self.assertEqual(result["ControlEnabled"], 0)
                self.assertEqual(
                    driver.read(InverterEquipmentRegister.ActivePower), 5800
                )
                with self.assertRaises(UnsupportedRegisterError):
                    driver.read_range(40562, quantity=2)
                for fault in (
                    "late",
                    "short",
                    "wrong_function",
                    "foreign_error",
                    "wrong_unit",
                    "protocol",
                ):
                    with self.subTest(fault=fault):
                        # PyModbus accepts other unit IDs for unit 0. Our
                        # default unit must also require an exact match.
                        driver.modbus_unit = 0 if fault == "wrong_unit" else 7
                        server.fault = fault
                        with self.assertRaises(InvalidResponseError):
                            driver.read_range(32080, quantity=2)
                        self.assertFalse(driver.isConnected())
                        server.fault = None
                        self.assertTrue(driver.connect())
                        self.assertEqual(
                            driver.read(InverterEquipmentRegister.ActivePower), 5800
                        )
                # Exercise the real collector too, including optional alarm reads.
                collector = ModbusDataCollector2000Delux(
                    inverter_factory=lambda **kwargs: driver
                )
                collector.enable_diagnostics(alarms=True)
                self.assertEqual(collector.getData()["/Ac/Power"], 5800)
                self.assertEqual(collector.getData()["/Diagnostics/DeviceStatus"], 512)
                self.check_power_samples(collector, server)
                self.check_replacement(driver, server)
            finally:
                if driver is not None:
                    driver.disconnect()
                server.shutdown()
                worker.join(timeout=5)
            self.assertEqual(set(server.functions), {3}, server.functions)

    def check_power_samples(self, collector, server):
        for high, low, expected in (
            (0x7FFF, 0xFFFF, None),
            (0x8000, 0, None),
            (0xFFFF, 0xFFFF, -1),
            (0, 0, 0),
            (0, 5800, 5800),
        ):
            server.registers = {**REGISTERS, 32080: high, 32081: low}
            self.assertEqual(collector.getData()["/Ac/Power"], expected)
            self.assertEqual(collector.power_sample_valid, expected is not None)

    def check_replacement(self, driver, server):
        def identity(serial):
            values = dict(REGISTERS)
            values.update(dict.fromkeys(range(30000, 30073), 0))
            values.update(dict.fromkeys(range(31000, 31015), 0))
            for address, text in (
                (30000, b"SUN2000-30KTL-M3"),
                (30015, serial),
                (30035, b"v1"),
            ):
                for i, (word,) in enumerate(struct.iter_unpack(">H", text)):
                    values[address + i] = word
            server.registers = values

        identity(b"A001")
        monitor = ModbusDataCollector2000Delux(inverter_factory=lambda **kw: driver)
        self.assertEqual(monitor.getStaticData()["SN"], "A001")
        self.assertEqual(monitor.getData()["/Ac/MaxPower"], 30000)
        driver.disconnect()
        identity(b"B001")
        self.assertIsNone(monitor.getData())
        self.assertFalse(monitor.power_sample_valid)
        identity(b"A001")
        driver.disconnect()
        self.assertEqual(monitor.getData()["/Ac/Power"], 5800)
        self.assertEqual(
            monitor.read_diagnostic(37100, quantity=1, retries=1, retry_delay=0),
            b"\x00\x01",
        )


if __name__ == "__main__":
    print(f"Testing real pymodbus {importlib.metadata.version('pymodbus')}", flush=True)
    unittest.main()
