"""The upgrade report must distinguish missing evidence from a working service."""

from pathlib import Path
import json
import sys

import pytest

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from simulate_shadow_stability import records  # noqa: E402


def snapshot():
    record = list(records("dual-mppt", 12))[-1]
    record["shadow"].update(
        {
            "Victron/Mode": "grid",
            "Victron/MeterState": "active",
            "Victron/Watchdog": "healthy",
        }
    )
    return dict(
        version=1,
        venus="v3.90-beta22",
        hub4control="1.4.6",
        hub_running=True,
        dvcc=1,
        quattros=3,
        modules=16,
        capacity=72.96,
        charge=14,
        discharge=16,
        floor=80,
        vaillant=1,
        autostart=True,
        service=True,
        limit_present=False,
        control_enabled=0,
        shadow=record,
    )


def test_complete_evidence_only_reports_monitoring():
    from venus_preflight import assess

    r = assess(snapshot())
    assert r["monitoring"] == "pass"
    assert r["missing_paths"] == [] and not r["control_authorized"]


@pytest.mark.parametrize(
    "k,v",
    [
        ("hub4control", "1.4.5"),
        ("venus", "v3.90-beta23"),
        ("hub_running", False),
        ("dvcc", 0),
        ("quattros", 2),
        ("modules", 15),
        ("capacity", 38),
        ("charge", 9.6),
        ("discharge", 9.6),
        ("vaillant", 0),
        ("autostart", False),
        ("service", False),
        ("limit_present", True),
        ("control_enabled", 1),
        ("floor", False),
    ],
)
def test_invalid_site_is_never_reported_as_pass(k, v):
    from venus_preflight import assess

    x = snapshot()
    x[k] = v
    assert assess(x)["monitoring"] != "pass"


def test_unsupported_missing_and_unknown_are_not_success():
    from venus_preflight import assess

    x = snapshot()
    x.pop("vaillant")
    del x["shadow"]["shadow"]["Victron/L2/OutputPower"]
    r = assess(x)
    assert r["checks"]["vaillant"] == "unknown"
    assert "/Ac/Out/L2/P" in str(r["missing_paths"])
    assert r["monitoring"] != "pass"


@pytest.mark.parametrize(
    "key,v",
    [
        ("Victron/Mppt1/Connected", 0),
        ("Victron/Mppt2/Instance", 279),
        ("Victron/BatteryConnected", 0),
        ("Victron/Source", 2),
        ("Victron/Hub", 0),
        ("Victron/DynamicEssActive", 0),
        ("Victron/DynamicEssError", 6),
        ("Victron/State", "meter-lost"),
        ("Victron/LastUpdateTimestamp", 1000),
        ("Victron/L1/InputPower", None),
        ("GridPower", 99999),
    ],
)
def test_bad_telemetry_blocks_snapshot(key, v):
    from venus_preflight import assess

    x = snapshot()
    x["shadow"]["shadow"][key] = v
    assert assess(x)["monitoring"] != "pass"


def test_compare_includes_regression_and_settings_not_power_noise():
    from venus_preflight import assess

    before = snapshot()
    before["venus"] = "v3.87"
    after = snapshot()
    after.update(vaillant=0, capacity=38)
    after["shadow"]["shadow"]["Victron/Hub4Mode"] = 2
    after["shadow"]["shadow"]["Victron/BatteryPower"] = 431
    r = assess(after, before)
    assert set(r["changes"]) == {"venus", "vaillant", "capacity", "Hub4Mode"}
    assert "vaillant" in r["regressions"]


def test_shadow_file_alone_never_claims_autostart_or_firmware(tmp_path):
    import subprocess

    p = tmp_path / "shadow.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in records("clouds", 44)))
    result = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-IS",
                str(TOOLS / "venus_preflight.py"),
                "--shadow",
                str(p),
            ]
        )
    )
    assert result["monitoring"] == "incomplete"
    assert result["checks"]["venus"] == result["checks"]["autostart"] == "unknown"
    assert result["checks"]["meter"] == "pass"
    assert result["coverage"]["compared_s"] > 0


def test_single_snapshot_rejects_unaligned_gx_even_with_grid_flag():
    from venus_preflight import assess

    x = snapshot()
    x["shadow"] = list(records("clouds", 45))[-1]
    assert assess(x)["checks"]["aligned"] == "fail"


def test_boot_check_requires_exact_active_entry_and_service_target(tmp_path):
    from venus_snapshot import boot

    root = tmp_path / "driver"
    (root / "service").mkdir(parents=True)
    for path in ("install.sh", "service/run"):
        (root / path).touch(mode=0o755)
    rc = tmp_path / "rc.local"
    rc.write_text(f"# sh {root}/install.sh\n")
    rc.chmod(0o755)
    link = tmp_path / "service"
    assert boot(root, rc, link) == (False, False)
    link.symlink_to(root / "service")
    rc.write_text(f"#!/bin/sh\nsh {root}/install.sh\n")
    assert boot(root, rc, link) == (True, True)
    (root / "service/run").chmod(0o644)
    assert boot(root, rc, link) == (True, False)


def test_inventory_requires_eebus_and_checks_limit_presence():
    from venus_snapshot import inventory

    raw = {"Ac/PowerLimit": None, "Diagnostics/PowerReadiness/ControlEnabled": 0}
    heat = {"ProductName": "Vaillant", "Connected": 1, "Mgmt/Connection": "LAN"}
    assert inventory(raw, [heat]) == dict(
        vaillant=None, limit_present=True, control_enabled=0
    )
    heat["Mgmt/Connection"] = "EEBUS"
    assert inventory({}, [heat])["vaillant"] == 1
    heat["Connected"] = 0
    assert inventory({}, [heat])["vaillant"] == 0
    assert inventory(None, [])["limit_present"] is None


def test_controller_version_uses_package_metadata(tmp_path):
    from venus_snapshot import package_version

    assert package_version([tmp_path / "missing"]) is None
    path = tmp_path / "hub4control.control"
    path.write_text("Package: hub4control\nVersion: 1.4.6-r0\n")
    assert package_version([path]) == "1.4.6"


def test_monitoring_needs_aligned_recorded_site_and_known_source():
    from venus_preflight import assess

    for k, v in (
        ("Victron/Watchdog", "timeout"),
        ("Victron/MeterState", "stale"),
        ("Victron/Mode", "generator"),
    ):
        x = snapshot()
        x["shadow"]["shadow"][k] = v
        assert assess(x)["monitoring"] == "review"


def test_compare_flags_unexpected_phase_mode_change():
    from venus_preflight import assess

    before = snapshot()
    after = snapshot()
    after["shadow"]["shadow"]["Victron/Hub4Mode"] = 2
    assert assess(after, before)["monitoring"] == "review"


def test_malformed_snapshot_never_hides_missing_export():
    from venus_preflight import assess

    with pytest.raises(ValueError):
        assess(dict(version=1, shadow=[]))


def test_local_export_only_reads_bus_and_filters_identifiers(tmp_path):
    from venus_snapshot import collect, PREFIX, SERVICE
    from capture_shadow import PV_KEYS

    version = tmp_path / "opt/victronenergy/version"
    version.parent.mkdir(parents=True)
    version.write_text("v3.90-beta22\nVictron Energy")
    s = snapshot()["shadow"]
    raw = {
        **s["pv"],
        **{"Diagnostics/Shadow/" + k: v for k, v in s["shadow"].items()},
        "Diagnostics/PowerReadiness/ControlEnabled": 0,
        "Diagnostics/PowerControl/Language": "uk",
        "Diagnostics/PowerControl/Blockers": "private",
        "Diagnostics/PowerControl/Serial": "private",
        "Diagnostics/PowerControl/MaxPower": 30000,
        "Serial": "private",
    }
    vebus = PREFIX + "vebus.lab"
    bms = PREFIX + "battery.lab"
    values = {
        SERVICE: {"/": raw},
        PREFIX
        + "system": {
            "/VebusService": vebus,
            "/ActiveBmsService": bms,
            "/Control/Dvcc": 1,
        },
        vebus: {f"/Devices/{i}/ProductName": "Quattro 10" for i in range(3)},
        bms: {"/System/NrOfModulesOnline": 16},
        PREFIX
        + "heatpump.a": {
            "/ProductName": "Vaillant",
            "/Connected": 1,
            "/Mgmt/Connection": "EEBUS",
        },
    }

    class Bus:
        def list_names(self):
            return list(values)

        def call_blocking(self, name, path, interface, method, *args, **kwargs):
            assert method == "GetValue" and interface == "com.victronenergy.BusItem"
            return values[name].get(path)

    data = collect(Bus(), tmp_path / "driver", system_root=tmp_path, read_error=OSError)
    assert data["quattros"] == 3 and data["vaillant"] == 1 and data["modules"] == 16
    assert "private" not in json.dumps(data)
    assert data["power_panel"]["Language"] == "uk"
    assert data["power_panel"]["MaxPower"] == 30000
    assert set(data["shadow"]["pv"]) == set(PV_KEYS)
