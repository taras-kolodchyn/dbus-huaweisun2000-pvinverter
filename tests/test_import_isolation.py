"""Verify collection in fresh interpreters, including preloaded platform modules."""

from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("reverse", [False, True])
def test_collection_keeps_the_real_client_and_restores_platform_modules(reverse):
    root = Path(__file__).resolve().parents[1]
    modules = [
        "test_connector_modbus",
        "test_inverter",
        "test_service",
        "test_config_defaults",
    ]
    if reverse:
        modules.reverse()
    code = """
import importlib, sys
from types import ModuleType
sys.path[:0] = ["tests", "src", "tools"]
import pymodbus.client.sync as tcp
import dbus_huaweisun2000_pvinverter as package
import dbus_huaweisun2000_pvinverter.config as config
import dbus_huaweisun2000_pvinverter.connector_modbus as collector
from dbus_huaweisun2000_pvinverter.sun2000_modbus import inverter
platform = {key: ModuleType(key) for key in ("gi", "vedbus", "dbus")}
sys.modules.update(platform)
before = sys.path.copy()
entry = package.main
names = ("main", "settings", "poll_cycle", "lifecycle")
scoped = [package.__name__ + "." + name for name in names]
saved = {key: sys.modules.get(key) for key in scoped}
for name in sys.argv[1:]:
    importlib.import_module(name)
assert all(sys.modules.get(k) is v for k,v in platform.items())
assert sys.modules[config.__name__] is config
assert sys.modules[collector.__name__] is collector
assert inverter.ModbusTcpClient is tcp.ModbusTcpClient
assert package.main is entry
assert all(sys.modules.get(key) is value for key, value in saved.items())
assert sys.path == before
"""
    proc = subprocess.run(
        [sys.executable, "-IB", "-c", code, *modules],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
