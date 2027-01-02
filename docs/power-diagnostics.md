# Power control diagnostics

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions)

The optional probe is **off by default** and independent of Shadow Mode. `configure.sh --power-probe 1` changes only the GX driver setting `/Settings/HuaweiSUN2000/PowerProbe` and restarts the driver. Use `--power-probe 0` to disable it. This option adds FC03 reads on the existing inverter connection. A slow reply may delay the next PV poll.

The driver reads at most one register range per cycle after PV and any meter read, at least five seconds apart. It waits five minutes after a completed scan before starting again. A failed PV poll, unusable rating or device status outside 512 and 513 clears the snapshot. Use `/Diagnostics/PowerReadiness/` on the PV service. Each `R<address>/Status` distinguishes unknown, readable, unsupported, invalid and read errors. `Value` is blank when unavailable.

| Register | Diagnostic value |
| --- | --- |
| 40125, 40126 | Percentage limit and watt limit. A lower setting is flagged as an existing limit. |
| 42014 | Remote scheduling flag. Zero flags disabled scheduling. |
| 42017 | Active power gradient in %/s |
| 42019 | Command duration in seconds. Zero and values above 60 receive separate warnings. |
| 45086 | Fast scheduling flag, with availability reported separately |
| 42143 | Raw value only. Its overfrequency mapping is unverified for this model. |

The [Huawei register definitions](https://www.holzheizer-forum.de/attachment/36648-huawei-modbus-register-aktuell-pdf/#page=27) and [model-specific definitions](https://community.jeedom.com/uploads/short-url/cEJpNRU5j3k0LvPW43eRU7nKzfr.pdf#page=37) vary by firmware and inverter family. Check `State`, `Reasons` and `LastUpdateTimestamp`. A scan with no detected blocker still reports `unverified`. Reading a register cannot prove write acceptance, response speed, automatic fallback or island protection. `ControlEnabled` stays zero and the driver never publishes `/Ac/PowerLimit`.

## Power control preview for Venus OS 3.90

The driver publishes a read-only summary under `/Diagnostics/PowerControl/` on the existing PV service when either Shadow Mode or the register probe is already enabled. Both options remain off by default. The summary adds no Modbus traffic, settings or ESS endpoints. It shares the GX language setting with the Smart Meter display. The HTML preview runs locally and does not add a page to Remote Console or VRM.

| Fields | Meaning |
| --- | --- |
| `PowerControl`, `EssControl`, `AutoRecovery` | Always 0. These describe the driver's capabilities. The system ESS settings are independent. |
| `ShadowMode` | 1 when the driver is configured to simulate. Check the reasons for missing or invalid measurements. |
| `MaxPower`, `Position`, `Mode` | Reported `/Ac/MaxPower` in watts, configured PV position (0 AC-In 1, 1 AC-Out, 2 AC-In 2), and observed ESS phase mode (`Total`, `PerPhase`, `External` or `unknown`). The power value clears after a failed PV poll. |
| `HardwareTimeout`, `EmergencyProtection` | Always `unverified`. Reading a duration from 42019 cannot demonstrate expiry or emergency protection. |
| `Reasons`, `Blockers`, `Language` | Comma-separated codes, their explanation and the display language. Ukrainian follows the GX language, with English as fallback. |

Generate a self-contained local preview from the repository root. Each command requires a new output file.

```bash
python3 -IS tools/venus_control_panel.py --demo uk --output preview-uk.html
python3 -IS tools/venus_control_panel.py --demo en --output preview-en.html
python3 -IS tools/venus_control_panel.py --snapshot snapshot.json --output panel.html
```

The demos use synthetic 30,000 W, AC-In 2 and Total values. The snapshot option uses a saved [Venus inventory](../tools/venus_snapshot.py) with the `power_panel` section and its recorded GX language. Older inventories and Shadow Mode logs lack this section. Open the generated HTML in a browser to inspect the values and expand the diagnostic codes. The page has no live connection, scripts or controls for applying changes.
