"""Private GX snapshots, release comparison and isolated lab evidence."""

import json
from pathlib import Path

import pytest

from offline_cli import compare_isolated, run_tool
from test_venus_preflight import snapshot
from venus_backup import FILES, SETTINGS, indicators, load, save, driver_digest
from venus_preflight import PATHS
from venus_upgrade import BASE, TARGET, history_valid, laboratory, report


def bundle(i=0):
    snap = snapshot()
    snap.update(
        venus=TARGET if i == 1 else BASE,
        hub4control="1.4.6" if i == 1 else "1.4.5",
        device="a" * 64,
        driver="b" * 64,
        boot_id=str(i) * 64,
        captured_at=1011 + i,
        meter_time=1010,
        meter_state="online",
        meter_type=1,
        pv_instance=1,
        direct={k: snap["shadow"]["shadow"]["Victron/" + k] for k in PATHS},
        indicators=dict(
            instance=301, connected=1, readonly=True, gx=True, vrm=True, matched=True
        ),
    )
    settings = dict(
        ModbusHost="private.host",
        ModbusPort=502,
        ModbusUnit=1,
        PhaseTypeOverride="Auto",
        CustomName="private name",
        Position=1,
        UpdateTimeMS=3000,
        PowerCorrectionFactor=0.995,
        SmartMeter=2,
        ShadowMode=1,
        PowerProbe=1,
        pv_instance="pvinverter:1",
        meter_instance="switch:301",
        language="uk",
        timezone="UTC",
    )
    history = dict(
        version=1, period=0, source="private-serial/1/UTC", days=[[5, 200, 100]]
    )
    return snap, settings, history


def lab():
    cases = []
    for mode, position, monitor in (
        (1, 2, True),
        (1, 2, False),
        (1, 1, False),
        (2, 1, False),
    ):
        watts = 8950 if mode == 1 else 5950
        cases.append(
            dict(
                build=TARGET,
                controller="1.4.6",
                mode=mode,
                position=position,
                monitor=monitor,
                loads=[2000, 3000, 4000],
                seconds=13,
                status={
                    "Ess/EnergyMeterInUse": 1,
                    "Alarms/NoGridMeter": 0,
                    "PvPowerLimiterActive": 1,
                },
                shadow_w=watts,
                calls_w=[] if monitor else [watts, watts],
                requests=(
                    []
                    if monitor
                    else [
                        dict(
                            watts=watts,
                            readback_w=watts,
                            accepted=True,
                            tick=t,
                            value_type="Double",
                        )
                        for t in (4, 9)
                    ]
                ),
                fallback_s=58,
                fallback_w=30000,
            )
        )
    return dict(version=1, indicator_lab=True, cases=cases)


def store(path, inputs):
    data = path.parent / "history"
    data.write_text(json.dumps(inputs[2]))
    save(path, *inputs[:2], data)


def test_complete_cli_compares_both_boots_without_printing_secrets(tmp_path):
    args = []
    for i, key in enumerate(("before", "after", "rollback")):
        path = tmp_path / key
        store(path, bundle(i))
        args.extend(["--" + key, str(path)])
    data = tmp_path / "lab.json"
    data.write_text(json.dumps(lab()))
    result = compare_isolated("venus_upgrade.py", *args, "--lab", data)
    assert result.returncode == 0, result.stderr
    out = result.stdout
    r = json.loads(out)
    assert r["monitoring"] == "pass" and not r["automatic_upgrade"]
    assert not r["control_authorized"] and r["manual_checks"] and r["rollback_plan"]
    assert r["stages"]["after"]["changed_fields"] == ["hub4control", "venus"]
    assert r["stages"]["rollback"]["regressions"] == []
    assert "private" not in out and "a" * 64 not in out


def test_cannot_overwrite_or_follow_bundle_links(tmp_path):
    path = tmp_path / "bundle"
    store(path, bundle())
    assert load(path) == bundle()
    assert path.stat().st_mode & 0o777 == 0o700
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in path.iterdir())
    with pytest.raises(FileExistsError):
        store(path, bundle(1))
    history = tmp_path / "history"
    history.write_bytes((path / "meter.json").read_bytes())
    (path / "meter.json").unlink()
    (path / "meter.json").symlink_to(history)
    with pytest.raises(ValueError):
        load(path)
    with pytest.raises(ValueError):
        save(tmp_path / "again", *bundle()[:2], path / "meter.json")


@pytest.mark.parametrize("name", (*FILES, "manifest.json"))
def test_corrupt_backup_is_rejected(tmp_path, name):
    path = tmp_path / "bundle"
    store(path, bundle())
    (path / name).write_text("{}")
    with pytest.raises(ValueError):
        load(path)


@pytest.mark.parametrize(
    "key,value",
    [
        ("device", "1" * 64),
        ("boot_id", "0" * 64),
        ("driver", "c" * 64),
        ("captured_at", 1011),
        ("meter_type", 0),
        ("meter_state", "partial"),
        ("meter_time", 999),
        ("meter_time", 1100),
        ("vaillant", None),
        ("vaillant", 0),
        ("limit_present", True),
        ("control_enabled", 1),
        ("venus", BASE),
        ("hub4control", "1.4.7"),
        ("indicators", None),
        ("pv_instance", 7),
    ],
)
def test_bad_upgrade_changes_are_reported_even_if_rollback_recovers(key, value):
    after = bundle(1)
    after[0][key] = value
    result = report(bundle(), after, bundle(2), lab())
    assert result["monitoring"] != "pass"
    assert result["stages"]["after"]["monitoring"] != "pass"
    assert result["stages"]["rollback"]["monitoring"] == "pass"


def test_independent_direct_paths_and_unknown_baseline():
    after = bundle(1)
    after[0]["direct"].pop("L2/OutputPower")
    result = report(bundle(), after, lab=lab())["stages"]["after"]
    assert result["lost_paths"] == ["vebus/Ac/Out/L2/P"]
    assert not result["missing_shadow"] and "direct_paths" in result["regressions"]
    assert report(lab=lab())["monitoring"] == "incomplete"
    assert report(bundle(), bundle(1))["missing"] == ["lab"]
    with pytest.raises(ValueError):
        report(after=after)


def test_rollback_needs_new_boot_and_matching_package():
    rollback = bundle(2)
    rollback[0].update(boot_id="1" * 64, hub4control="1.4.6")
    r = report(bundle(), bundle(1), rollback, lab())["stages"]["rollback"]
    assert r["checks"]["sequence"] == r["checks"]["restored_controller"] == "fail"


@pytest.mark.parametrize("key", SETTINGS)
def test_setting_loss_never_silently_passes(key):
    after = bundle(1)
    after[1][key] = None
    r = report(bundle(), after, lab=lab())
    assert r["monitoring"] == "review"
    assert r["stages"]["after"]["changed_settings"] == [key]
    assert r["stages"]["after"]["missing_settings"] == [key]


def test_history_retains_openings_until_expiry_and_rejects_reset():
    _, s, h = bundle()
    today = 370 * 86400
    old = dict(h, days=[[i * 86400, 200 + i, 100] for i in range(370)])
    new = dict(h, days=old["days"][1:] + [[today, 570, 100]])
    assert history_valid(new, s, today, old)
    assert not history_valid(dict(new, days=new["days"][1:]), s, today, old)
    assert not history_valid(dict(new, source="replacement/1/UTC"), s, today, old)
    assert not history_valid(dict(h, days=[[0, 2, 2], [86400, 3, 1]]), s, 86400)
    assert not history_valid(dict(h, days=[[0, 2, 2], [10, 3, 4]]), s, 1011)
    assert history_valid(None, s, 1011) is None


@pytest.mark.parametrize(
    "days",
    [
        [[0, 200, 100], [86401, 201, 101]],  # Future reading on the same day.
        [[0, 200, 100], [86400, 199, 101]],  # Import counter reset.
        [[0, 200, 100], [86400, 201, True]],
        [[0, 200, 100], [86400, 201]],
        [[0, 200, 100]],
    ],
)
def test_invalid_openings_cannot_pass_upgrade_review(days):
    _, settings, history = bundle()
    assert history_valid(dict(history, days=days), settings, 86400) is False


def test_panel_routes_and_directions():
    panel = dict(Connected=1, DeviceInstance=301)
    for i, v in enumerate((0, -250, -300, 20, 30, 1, 2, 50, -1, 1)):
        for channel, flag in (
            [(i, 2), (i + 10, 4)] if i in (1, 2, 3, 4, 8) else [(i, 6 if i else 0)]
        ):
            root = f"GenericInput/{channel}/"
            panel[root + "Settings/ShowUIInput"] = flag
            panel[root + "Value"] = v
            panel[root + "Status"] = 0
    raw = {
        "Diagnostics/SmartMeter/" + k: v
        for k, v in zip(
            ("Power", "L1/Power", "L2/Power", "L3/Power", "Frequency"),
            (250, 300, -20, -30, 50),
        )
    }
    assert indicators(raw, panel)["matched"]
    for field, value, check in (
        ("GenericInput/11/Value", 250, "matched"),
        ("GenericInput/5/Value", 1.05, "matched"),
        ("GenericInput/8/Status", 1, "gx"),
        ("GenericInput/18/Settings/ShowUIInput", 0, "vrm"),
        ("SwitchableOutput/1/State", None, "readonly"),
    ):
        assert indicators(raw, {**panel, field: value})[check] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("build", BASE),
        ("calls_w", []),
        ("fallback_w", 8950),
        ("fallback_s", 61),
        ("requests", []),
        ("controller", "1.4.5"),
        ("mode", 2),
        ("position", 1),
    ],
)
def test_lab_rejects_incomplete_or_duplicate_cases(field, value):
    data = lab()
    data["cases"][1][field] = value
    assert laboratory(data)["status"] == "review"


def test_lab_requires_silent_monitor_and_real_readback():
    data = lab()
    data["cases"][0].update(calls_w=[1], requests=[dict(watts=1)])
    assert laboratory(data)["status"] == "review"
    data = lab()
    data["cases"][2]["requests"][0]["readback_w"] = 30000
    assert laboratory(data)["status"] == "review"


def test_local_collector_keeps_settings_private_and_only_reads(tmp_path):
    from venus_snapshot import collect, PREFIX

    version = tmp_path / "opt/victronenergy/version"
    version.parent.mkdir(parents=True)
    version.write_text(BASE)
    root = Path(__file__).resolve().parents[1]
    path = tmp_path / "copy"
    name = PREFIX + "settings"
    values = {SETTINGS[k]: v for k, v in bundle()[1].items()}

    class Bus:
        def list_names(self):
            return [name]

        def call_blocking(self, service, path, interface, method, *args, **kwargs):
            assert service == name and method == "GetValue"
            return values.get(path)

    snap = collect(
        Bus(), root, system_root=tmp_path, read_error=OSError, backup_dir=path
    )
    assert "private" not in json.dumps(snap)
    assert load(path) == (snap, bundle()[1], None)
    assert snap["driver"] == driver_digest(root) and snap["driver"]
    assert report(load(path))["monitoring"] != "pass"


def test_fresh_but_disagreeing_gx_and_shadow_settings():
    after = bundle(1)
    after[0]["direct"]["Hub4Mode"] = 2
    after[0]["direct"]["BatteryPower"] = 123
    result = report(bundle(), after, lab=lab())["stages"]["after"]
    assert result["direct_mismatches"] == ["Hub4Mode"]
    assert "direct_alignment" in result["regressions"]


def test_ignore_legacy_period_like_the_display():
    _, settings, history = bundle()
    assert history_valid(dict(history, period=5), settings, 1011)
    assert not history_valid(dict(history, period=6), settings, 1011)


def test_collector_to_report_with_simulated_gx(tmp_path, monkeypatch):
    from venus_snapshot import collect, PREFIX, SERVICE, PANEL
    from dbus_huaweisun2000_pvinverter.victron_reader import _requests

    def put(path, text, mode=0o600):
        path = tmp_path / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(mode)

    data, settings, history = bundle()
    root = tmp_path / "driver"
    put("driver/install.sh", "", 0o700)
    put("driver/service/run", "", 0o700)
    put("driver/service/log/run", "", 0o700)
    put("driver/src/dbus_huaweisun2000_pvinverter/main.py", "pass")
    put("data/rc.local", f"sh {root}/install.sh", 0o700)
    (tmp_path / "service").mkdir()
    (tmp_path / "service/driver").symlink_to(root / "service")
    put("data/dbus-huaweisun2000-meter.json", json.dumps(history))
    put("proc/device-tree/serial-number", "gx-private")
    vebus, bms = PREFIX + "vebus.gx", PREFIX + "battery.pylontech"
    local = PREFIX + "settings"
    shadow = data["shadow"]
    raw = dict(shadow["pv"], DeviceInstance=1)
    raw.update({"Diagnostics/Shadow/" + k: v for k, v in shadow["shadow"].items()})
    raw["Diagnostics/PowerReadiness/ControlEnabled"] = 0
    meter = {
        "Power": 6,
        "L1/Power": 1,
        "L2/Power": 2,
        "L3/Power": 3,
        "Frequency": 50,
        "State": "online",
        "Type": 1,
        "LastUpdateTimestamp": 1010,
    }
    raw.update({"Diagnostics/SmartMeter/" + k: v for k, v in meter.items()})
    panel = dict(DeviceInstance=301, Connected=1)
    for index, value in enumerate([-6, -1, -2, -3, 1, 2, 50, -1], 1):
        shared = index in (5, 6, 7)
        for channel, flag in (
            [(index, 6)] if shared else [(index, 2), (index + 10, 4)]
        ):
            prefix = f"GenericInput/{channel}/"
            panel[prefix + "Settings/ShowUIInput"] = flag
            panel[prefix + "Value"] = value
            panel[prefix + "Status"] = 0
    values = {
        SERVICE: {"/": raw},
        PANEL: {"/": panel},
        PREFIX + "hub4": {},
        PREFIX
        + "system": {
            "/VebusService": vebus,
            "/ActiveBmsService": bms,
            "/Control/Dvcc": 1,
            "/Control/ActiveSocLimit": 80,
        },
        PREFIX + "solarcharger.1": {},
        PREFIX + "solarcharger.2": {},
        vebus: {f"/Devices/{i}/ProductName": "Quattro" for i in range(3)},
        bms: {"/System/NrOfModulesOnline": 16},
        PREFIX
        + "heatpump.test": {
            "/ProductName": "Vaillant",
            "/Mgmt/Connection": "EEBUS",
            "/Connected": 1,
        },
        local: {SETTINGS[k]: v for k, v in settings.items()},
    }
    for field, value in (
        ("BatteryCapacity", 72.96),
        ("BatteryChargeLimit", 14),
        ("BatteryDischargeLimit", 16),
    ):
        values[local]["/Settings/DynamicEss/" + field] = value
    for k, (name, path) in _requests(
        dict(Names=values, vebus=vebus, battery=bms)
    ).items():
        values[name][path] = data["direct"][k]

    class Bus:
        def list_names(self):
            return list(values)

        def call_blocking(self, name, path, interface, method, *args, **kwargs):
            assert method == "GetValue"
            return values[name].get(path)

    bundles = []
    for tick, release in enumerate((BASE, TARGET, BASE)):
        monkeypatch.setattr("time.time", lambda: 1011 + tick)
        put("opt/victronenergy/version", release)
        put("proc/sys/kernel/random/boot_id", str(tick))
        put("var/lib/opkg/info/hub4control.control", "Version: 1.4.6-r0")
        path = tmp_path / str(tick)
        collect(Bus(), root, system_root=tmp_path, read_error=OSError, backup_dir=path)
        bundles.append(load(path))
    result = report(*bundles, lab=lab())
    assert result["monitoring"] == "pass", result


def test_backup_requires_complete_settings_before_creating_directory(tmp_path):
    snap, settings, _ = bundle()
    del settings["ModbusUnit"]
    path = tmp_path / "incomplete"
    with pytest.raises(ValueError, match="settings list"):
        save(path, snap, settings, tmp_path / "history")
    assert not path.exists()
    assert driver_digest(tmp_path) is None


def test_bundle_directory_alias_cannot_substitute_another_snapshot(tmp_path):
    path = tmp_path / "original"
    store(path, bundle())
    alias = tmp_path / "alias"
    alias.symlink_to(path, target_is_directory=True)
    with pytest.raises(ValueError, match="directory link"):
        load(alias)
    assert load(path) == bundle()


@pytest.mark.parametrize(
    "field", ["ModbusHost", "PhaseTypeOverride", "language", "timezone"]
)
def test_whitespace_is_not_a_valid_baseline_setting(field):
    before = bundle()
    before[1][field] = "  "
    stage = report(before)["stages"]["before"]
    assert stage["checks"]["settings"] == "fail"
    assert stage["monitoring"] == "review"


@pytest.mark.parametrize("field", ["direct", "indicators"])
def test_malformed_post_boot_evidence_never_emits_a_status(tmp_path, field):
    before, after = tmp_path / "before", tmp_path / "after"
    store(before, bundle())
    bad = bundle(1)
    bad[0][field] = ["invalid"]
    store(after, bad)
    assert not run_tool(
        "venus_upgrade.py", "--before", before, "--after", after, expected=2
    )


def test_missing_meter_time_requires_fresh_evidence():
    after = bundle(1)
    del after[0]["meter_time"]
    result = report(bundle(), after, lab=lab())
    stage = result["stages"]["after"]
    assert stage["checks"]["meter_fresh"] == "unknown"
    assert result["monitoring"] == stage["monitoring"] == "incomplete"
    assert not result["control_authorized"]


@pytest.mark.parametrize("patch", [dict(version=2), dict(indicator_lab=1)])
def test_unknown_lab_format_cannot_approve_an_upgrade(patch):
    result = report(bundle(), bundle(1), lab={**lab(), **patch})
    assert result["lab"]["status"] == result["monitoring"] == "review"
    assert not result["automatic_upgrade"] and not result["control_authorized"]


def test_post_boot_bundle_alone_is_not_an_upgrade_comparison(tmp_path):
    path = tmp_path / "after"
    store(path, bundle(1))
    assert not run_tool("venus_upgrade.py", "--after", path, expected=2)
