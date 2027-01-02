"""The preview is never a source of permission to control an inverter."""

import json
from pathlib import Path
import subprocess
import sys

import pytest

from dbus_huaweisun2000_pvinverter import power_panel as panel

TOOL = Path(__file__).resolve().parents[1] / "tools/venus_control_panel.py"


def sample(**changes):
    data = dict(
        language="uk_UA",
        watts=30000.0,
        position=2,
        shadow=True,
        gx=dict(
            State="grid",
            Mode="grid",
            Hub4Mode=1,
            Watchdog="healthy",
            MeterState="active",
            Position=2,
        ),
        probe=dict(State="unverified", Reasons="write-unverified,fallback-unverified"),
    )
    return panel.view(**{**data, **changes})


def test_no_input_can_unlock_controller():
    row = sample()
    assert row["ShadowMode"] == 1 and row["Mode"] == "Total"
    assert row["Position"] == 2 and row["MaxPower"] == 30000
    assert row["Language"] == "uk" and "запис" in row["Blockers"].lower()
    assert row["Reasons"].split(",") == [
        "read-only",
        "timeout-unverified",
        "protection-unverified",
    ]
    for lang in ("en", "uk-UA", "de", None):
        bad = sample(language=lang, probe=dict(State="ready", ControlEnabled=1))
        assert bad["PowerControl"] == bad["EssControl"] == bad["AutoRecovery"] == 0
        assert bad["HardwareTimeout"] == bad["EmergencyProtection"] == "unverified"
        assert "probe-incomplete" in bad["Reasons"]
        assert bad["Language"] == ("uk" if lang == "uk-UA" else "en")


@pytest.mark.parametrize(
    "state,reason",
    [
        ("island", "island"),
        ("generator", "generator"),
        ("meter-lost", "meter-unavailable"),
        ("separate-input", "separate-input"),
        ("ess-unavailable", "ess-unavailable"),
        ("gx-unavailable", "gx-unavailable"),
        ("inverter-lost", "inverter-lost"),
        ("recovering", "recovering"),
        ("something-new", "gx-unavailable"),
    ],
)
def test_gx_blockers_are_localized(state, reason):
    gx = dict(State=state, Hub4Mode=2, Position=1)
    a = sample(gx=gx, position=1)
    b = sample(gx=gx, position=1, language="en")
    assert reason in a["Reasons"].split(",")
    assert a["Mode"] == "PerPhase" and a["Reasons"] == b["Reasons"]
    assert a["Blockers"] != b["Blockers"]
    assert "something-new" not in b["Blockers"]


@pytest.mark.parametrize("invalid", [True, -1, 0, 3.5, 2**32, float("nan"), {}, None])
def test_invalid_inputs_do_not_inherit_demo_defaults(invalid):
    row = sample(
        watts=invalid,
        position=invalid if invalid != 0 else None,
        gx=dict(Hub4Mode=invalid if invalid != 0 else None),
    )
    assert row["MaxPower"] is None and row["Position"] is None
    assert row["Mode"] == "unknown"
    assert "invalid-power" in row["Reasons"]


def test_conflicts_and_register_failures_survive_translation():
    row = sample(
        position=1,
        probe=dict(
            State="blocked",
            Reasons="42017-read-error,scheduling-disabled,no-expiry,"
            "existing-limit,write-unverified,<script>",
        ),
    )
    for code in (
        "position-changed",
        "probe-incomplete",
        "scheduling-disabled",
        "no-expiry",
        "existing-limit",
    ):
        assert code in row["Reasons"].split(",")
    assert "<script>" not in str(row)
    assert "42014" in row["Blockers"] and "42019" in row["Blockers"]


def test_preview_is_offline_and_create_only(tmp_path):
    path = tmp_path / "panel.html"
    cmd = [sys.executable, "-IS", str(TOOL), "--demo", "uk", "--output", str(path)]
    subprocess.run(cmd, check=True)
    text = path.read_text()
    for expected in ('lang="uk"', "Демонстрація", "AC-In 2", "Total", "30", "42019"):
        assert expected in text
    assert "default-src 'none'" in text
    assert all(s not in text for s in ("<script", "<form", "https://", "http://"))
    assert subprocess.run(cmd, capture_output=True).returncode != 0
    assert path.read_text() == text


def test_snapshot_cannot_claim_enabled_control_or_insert_markup(tmp_path):
    src, dst = tmp_path / "input.json", tmp_path / "panel.html"
    src.write_text(
        json.dumps(
            dict(
                version=1,
                limit_present=True,
                control_enabled=1,
                venus="<script>private",
                power_panel=dict(
                    sample(),
                    PowerControl=1,
                    HardwareTimeout="verified",
                    Blockers="private",
                    Mode="private",
                    Reasons="private",
                ),
            )
        )
    )
    subprocess.run(
        [
            sys.executable,
            "-IS",
            str(TOOL),
            "--snapshot",
            str(src),
            "--output",
            str(dst),
        ],
        check=True,
    )
    text = dst.read_text()
    assert "private" not in text and "verified" not in text.replace("unverified", "")
    assert text.count("Не перевірено") == 2
    assert 'lang="uk"' in text and "Конфлікт" in text and "42019" in text


def test_position_accepts_dbus_integer_and_mode_conflict_blocks_ess():
    class Int32(int):
        pass

    row = sample(
        position=Int32(0),
        gx=dict(
            State="grid",
            Mode="grid",
            Position=0,
            Hub4Mode=3,
            Watchdog="timeout",
            MeterState="stale",
        ),
    )
    assert row["Position"] == 0
    assert row["Mode"] == "External" and row["EssControl"] == 0
    for code in ("meter-unavailable", "ess-unavailable", "gx-unavailable"):
        assert code in row["Reasons"].split(",")


@pytest.mark.parametrize(
    "code",
    [
        "invalid-bms-mppt-or-phases",
        "dynamic-ess-error",
        "invalid-grid-or-battery-power",
        "unknown-source-or-topology",
    ],
)
def test_gx_failure_preserves_specific_diagnosis(code):
    row = sample(gx=dict(State="gx-unavailable", Reason=code))
    assert code in row["Reasons"].split(",")
    assert panel.message(code, "uk") in row["Blockers"]


@pytest.mark.parametrize("source", ["island", "generator"])
def test_non_grid_source_warns_even_while_state_changes(source):
    row = sample(gx={"State": "recovering", "Mode": source})
    assert source in row["Reasons"].split(",")
    assert row["PowerControl"] == 0
