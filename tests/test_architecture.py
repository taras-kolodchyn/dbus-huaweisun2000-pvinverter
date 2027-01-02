"""Dependency boundaries checked without importing hardware or starting services."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "dbus_huaweisun2000_pvinverter"
CORE = {
    "gx_schema",
    "gx_plan",
    "settings_schema",
    "samples",
    "telemetry",
    "power_limiter",
    "power_shadow",
    "shadow_targets",
    "victron_shadow",
    "polling",
    "poll_watchdog",
    "pv_metrics",
    "string_health",
    "health_alarms",
    "config",
}


def imports(source, package):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            yield from (module + "." + a.name for a in node.names)
        if isinstance(node, ast.Call) and ast.unparse(node.func) in (
            "__import__",
            "importlib.import_module",
            "import_module",
        ):
            if node.args and isinstance(node.args[0], ast.Constant):
                yield node.args[0].value


def violations(name, dependencies, *, driver):
    for dep in dependencies:
        root, _, path = dep.partition(".")
        local = path.split(".")[0] if root == PACKAGE else None
        if driver:
            if root == "tools" or (ROOT / "tools" / (root + ".py")).is_file():
                yield dep
            if name == "process_watchdog" and (
                root in {"socket", "dbus", "gi", "vedbus", "pymodbus"}
                or (local is not None and local != "history")
            ):
                yield dep
            if name in CORE and (
                root
                in {
                    "socket",
                    "socketserver",
                    "gi",
                    "dbus",
                    "vedbus",
                    "pymodbus",
                    "subprocess",
                    "time",
                }
                or (local is not None and local not in CORE)
            ):
                yield dep
        elif (
            root == "pymodbus"
            or local
            in {
                "connector_modbus",
                "modbus_session",
                "pv_reader",
                "runtime",
                "process_watchdog",
                "block_reader",
                "sun2000_modbus",
                "__main__",
            }
            or (
                local == "main"
                and not (
                    name == "simulate_dbus_power_limit"
                    and path in {"main.DbusSun2000Service", "main._build_dbus_paths"}
                )
            )
            # Only the explicit FC03 diagnostic may open a client socket.
            # Keep the diagnostic out of all offline tools, including simulators.
            or root == "read_power_limits"
            or (root == "tools" and path.split(".")[0] == "read_power_limits")
            or (
                root in {"socket", "socketserver"}
                and name != "simulate_smart_dongle"
                and not (name == "read_power_limits" and root == "socket")
            )
        ):
            yield dep


@pytest.mark.parametrize("directory,driver", [("src", True), ("tools", False)])
def test_offline_layers_do_not_own_hardware_or_depend_on_simulators(directory, driver):
    failures = []
    for path in (ROOT / directory).rglob("*.py"):
        package = ".".join(path.relative_to(ROOT / directory).parent.parts)
        for dep in violations(
            path.stem, imports(path.read_text(), package), driver=driver
        ):
            failures.append((str(path.relative_to(ROOT)), dep))
    assert not failures


@pytest.mark.parametrize(
    "statement",
    [
        "from pymodbus.client import ModbusTcpClient as TCP",
        f"from {PACKAGE} import connector_modbus",
        f"from {PACKAGE}.sun2000_modbus import inverter",
        f"import {PACKAGE}.main",
        "import socket as tcp",
        "import read_power_limits",
        "from tools import read_power_limits",
        "importlib.import_module('pymodbus.client')",
    ],
)
def test_simulator_rule_rejects_imports_even_inside_functions(statement):
    deps = imports("def step():\n    " + statement, "")
    assert list(violations("simulate", deps, driver=False))


def test_power_model_cannot_import_its_readers_or_a_simulator():
    forbidden = "from . import victron_reader\nfrom simulate_power_limit import main"
    deps = imports(forbidden, PACKAGE)
    assert len(list(violations("power_shadow", deps, driver=True))) == 2


@pytest.mark.parametrize("event", ["socket.connect", "socket.bind", "socket.sendto"])
def test_test_process_blocks_external_addresses_without_contacting_them(event):
    import sys

    for host in ("inverter.invalid", "192.0.2.1", "0.0.0.0", "2001:db8::1"):
        with pytest.raises(RuntimeError, match="loopback"):
            sys.audit(event, None, (host, 502))
    for address in (("127.0.0.1", 0), ("::1", 5000), "/tmp/private-bus"):
        sys.audit(event, None, address)


@pytest.mark.parametrize(
    "dependency",
    [
        "dbus.bus",
        "gi.repository",
        "socket",
        "pymodbus",
        PACKAGE + ".main",
        PACKAGE + ".connector_modbus",
    ],
)
def test_process_watchdog_does_not_own_the_communication_stack(dependency):
    assert list(violations("process_watchdog", [dependency], driver=True)) == [
        dependency
    ]
