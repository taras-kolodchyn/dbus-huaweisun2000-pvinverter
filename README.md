# dbus-huaweisun2000-pvinverter

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/taras-kolodchyn/dbus-huaweisun2000-pvinverter)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases)
![Platform](https://img.shields.io/badge/platform-Venus%20OS%20(Cerbo%20GX)-informational)
[![Python Version](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![Build Status](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml/badge.svg?branch=main)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml)
![Last Commit](https://img.shields.io/github/last-commit/taras-kolodchyn/dbus-huaweisun2000-pvinverter)
![Commit Activity](https://img.shields.io/github/commit-activity/m/taras-kolodchyn/dbus-huaweisun2000-pvinverter)
![Code Style: Black](https://img.shields.io/badge/code%20style-black-000000.svg)
![GitHub all releases](https://img.shields.io/github/downloads/taras-kolodchyn/dbus-huaweisun2000-pvinverter/total)
![GitHub issues](https://img.shields.io/github/issues/taras-kolodchyn/dbus-huaweisun2000-pvinverter)
![GitHub pull requests](https://img.shields.io/github/issues-pr/taras-kolodchyn/dbus-huaweisun2000-pvinverter)

> **A D-Bus driver for seamless integration of Huawei SUN2000 inverters into Victron Cerbo GX / Venus OS**

---

## Overview

`dbus-huaweisun2000-pvinverter` brings live data from Huawei SUN2000 PV inverters directly into your Victron Venus OS (Cerbo GX) and VRM Portal without additional hardware.

The driver reads inverter data over Modbus TCP, publishes it on D-Bus as a `pvinverter`, and makes it available to Venus OS and VRM.

---

## Features

- Live monitoring of key Huawei inverter metrics in Venus OS and VRM
- Modbus TCP integration over WiFi or LAN
- Clean D-Bus service for native Victron consumers
- Install, restart, configure, and uninstall scripts
- Auto reconnect, range batching, and adaptive polling
- Live inverter status from Huawei register `32089`
- Optional [PV string and inverter health diagnostics](docs/pv-diagnostics.md) with local history and bilingual alarm descriptions
- Optional [Huawei Smart Meter indicators](#huawei-smart-meter-monitoring) on the GX and VRM Switches panes
- Optional [Shadow Mode](#shadow-mode) to compare two meter-based limits and simulate grid, island and generator operation with GX data
- Optional [power control diagnostics](#power-control-diagnostics) to check register availability using FC03 reads
- Containerized smoke and integration tests

---

## Requirements

- Victron Cerbo GX or another Venus OS device
- Venus OS (**v3.71+**), tested through **v3.87**
- Huawei SUN2000 inverter with Modbus TCP access
- Python 3.12 runtime on the target Venus OS image
- TCP port `502` reachable from the GX device to the inverter

> Venus OS firmware below v3.71 is not supported. Older releases ship an earlier Python runtime and will not run this version of the driver.

---

## Tested Compatibility

| Device | Version | Status |
| --- | --- | --- |
| Cerbo GX | Venus OS `v3.71` through `v3.87` | Supported |
| SUN2000-30KTL-M3 | Latest firmware | Supported |

- Venus OS versions before `v3.71` are not supported by the current Python 3.12 baseline.
- Other recent Huawei SUN2000 inverters should work if they support Modbus TCP.
- See [Issues](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/issues) for compatibility reports.

---

## Installation

### Download and deploy

Recommended for stable installs:

```bash
cd /data
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/latest/download/dbus-huaweisun2000-pvinverter.zip -O dbus-huaweisun2000-pvinverter.zip
rm -rf dbus-huaweisun2000-pvinverter
unzip dbus-huaweisun2000-pvinverter.zip -d dbus-huaweisun2000-pvinverter
cd dbus-huaweisun2000-pvinverter
chmod +x install.sh
sh install.sh
```

Or copy/clone the repository manually:

```bash
scp -r dbus-huaweisun2000-pvinverter root@venus:/data/
```

Or download `main` directly on the device:

```bash
cd /data
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/archive/refs/heads/main.zip -O dbus-huaweisun2000-pvinverter-main.zip
unzip dbus-huaweisun2000-pvinverter-main.zip
rm -rf dbus-huaweisun2000-pvinverter
mv dbus-huaweisun2000-pvinverter-main dbus-huaweisun2000-pvinverter
chmod +x dbus-huaweisun2000-pvinverter/install.sh
sh dbus-huaweisun2000-pvinverter/install.sh
```

---

## Usage

- The service autostarts after installation.
- Fresh installs stay idle until you replace the default host `255.255.255.255` with a real inverter IP.
- Check service status with `svstat /service/dbus-huaweisun2000-pvinverter`.
- Run a manual debug session with:

```bash
PYTHONPATH=/data/dbus-huaweisun2000-pvinverter/src python -m dbus_huaweisun2000_pvinverter
```

- Watch logs with:

```bash
tail -f /var/log/dbus-huaweisun2000/current | tai64nlocal
```

---

## Configuration

This project now targets **GUI-v2 only**.

Configure the driver directly on Venus OS:

```bash
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --host 192.168.211.50 --port 502 --unit 3
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --position 2 --custom-name "Huawei SUN2000"
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --vrm-instance 20
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --show
```

- The script writes settings under `com.victronenergy.settings`, so changes survive restarts.
- If you prefer manual editing, use Remote Console with `dbus-spy` and update `/Settings/HuaweiSUN2000/*`.
- Runtime log level can be overridden with `DBUS_HUAWEISUN2000_LOGLEVEL`.
- Dev-mode Modbus overrides are available via `DBUS_HUAWEISUN2000_MODBUS_HOST`, `DBUS_HUAWEISUN2000_MODBUS_PORT`, and `DBUS_HUAWEISUN2000_MODBUS_UNIT`.
- Runtime defaults are host `255.255.255.255`, port `502`, and unit `0`.
- If your inverter model naming is unusual, set `DBUS_HUAWEISUN2000_PHASE_TYPE` to `single-phase` or `three-phase` to override auto detection.

### Huawei Smart Meter monitoring

Monitoring is **off by default**. Enable it only if the SUN2000 exposes a meter through the same Modbus unit. To display live readings on a GX device with GUI-v2 and in VRM, use Venus OS 3.80 or later and run this command on the GX device.

```bash
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --smart-meter indicators
```

Open **Switches → Huawei Smart Meter** on the GX display, in Remote Console or on the VRM dashboard. The panel always shows **Today**. It combines today's import, export and balance in kWh with live total and phase power in W, frequency in Hz and meter status. There are no period controls.

The panel follows **Settings → General → Language** on the GX. Selecting **Українська** changes the labels on all three displays. The driver reads `/Settings/Gui/Language` and updates labels without restarting or polling Huawei. Other languages and unavailable settings use English.

У **Перемикачі → Huawei Smart Meter** завжди видно дані за **сьогодні**. Нова доба починається опівночі за часом Cerbo. Перший коректний показ після півночі стає початком відліку. Якщо облік почався пізніше, рядок **Історія обліку** показує фактичний інтервал. Наприклад, **29.12 08:57–11:11 · Частково** означає, що даних до 08:57 немає.

**On both displays, positive power means import and negative power means export.** This applies to the total and each phase. Imported and exported energy are separate non-negative amounts in kWh. **Balance = import − export**. A balance of +3 kWh means net import of 3 kWh. A balance of −3 kWh means net export of 3 kWh.

- Each live power row shows its own direction, **Import**, **Export** or **No net flow** at zero watts. A phase can export while the site imports overall.
- A negative total, phase power or net energy balance has a green bullet and green text on the local GX display. VRM Switches shows a star (✳️), green on macOS. VRM Remote Console uses the same remote label and renders the star in its normal text color. Today's balance can be negative even when the site is importing power right now.
- **Grid frequency** shows the meter status beside the Hz reading. If frequency is unavailable, **Meter** shows the status separately. Unavailable readings disappear until valid data returns.
- The driver uses the GX time zone at startup, falling back to GLib when Python lacks `zoneinfo` and to OS local time if neither can resolve the zone. At each local midnight the first valid pair of meter counters for the new day becomes its baseline. The displayed energy totals start at zero. The driver never resets the physical meter.
- The driver keeps up to 370 daily opening readings in `/data/dbus-huaweisun2000-meter.json` outside the installation directory. A restart reuses today's opening reading and ignores any previously saved period. A change of source or time zone starts a new history. If storage fails, monitoring continues in memory.
- The meter supplies energy counters for the entire site. The panel does not estimate energy from instantaneous power or add a grid tile or historical charts in VRM Advanced.

**Energy history** shows the available interval if the first valid pair arrived more than two minutes after midnight. For example, **Since 29 Dec 08:57** becomes **29 Dec 08:57–11:11 · Partial** as readings arrive. If counters are unavailable while the meter is online, the panel shows **Today · No data** and hides the energy rows.

| `--smart-meter` | What the driver publishes |
| --- | --- |
| `0` (default) | No meter requests or meter paths |
| `1` | Read-only diagnostics on the PV inverter service |
| `indicators` (stored as `2`) | Diagnostics and live indicators using the same readings |

The mode persists at `/Settings/HuaweiSUN2000/SmartMeter`. Changing it restarts the driver. Returning to mode `1` removes the indicators and keeps diagnostics available.

In indicator mode the driver registers `com.victronenergy.switch.huawei_smart_meter` with read-only [Generic Inputs](https://github.com/victronenergy/venus/wiki/dbus#generic-input-api). LocalSettings assigns a separate `switch` device instance. The service exports no `/SwitchableOutput` paths. Old dropdown and button commands cannot change the displayed day.

A single worker reads the inverter and meter in sequence on the existing connection while the GX responds to D-Bus reads. No Node-RED flow or GUI patch is required. The driver creates no `grid` or `acload` service, changes no ESS settings and sends no Modbus writes. PV power, yield and inverter status keep their original sources.

#### VRM on Mac still shows old controls

After upgrading or leaving Remote Console, VRM can keep a cached copy of the old panel. Close **Switches**, then open **Device list → Dashboard → Switches** for the same installation. Check that **Huawei Smart Meter** shows **Today** next to the kWh values and that the period controls have disappeared. Reopening the side panel alone may keep the cached view.

Якщо після оновлення на Mac залишилися старі кнопки, закрийте «Перемикачі» й відкрийте **Список пристроїв → Панель управління → Перемикачі**. Поруч зі значеннями у кВт·год має бути «Сьогодні». Перезапускати Cerbo не потрібно.

#### Smart Meter diagnostics

Open `com.victronenergy.pvinverter.sun2000` in `dbus-spy` and inspect `/Diagnostics/SmartMeter`. If meter values are available there but the group is missing, check the selected mode with `configure.sh --show` and look for the `switch` service and its `/GenericInput/0` status channel.

Signed channels 1–4 and 8 have remote display copies 11–14 and 18 for the different label formats. Each interface shows one copy. VRM discards channel metadata when a value becomes null. Hidden inputs used by VRM therefore have `Settings/ShowUIInput = 0`, `Status = 1` and a numeric placeholder of zero. Ignore these hidden values. Use the diagnostic paths below for automated monitoring.

The table lists paths relative to `/Diagnostics/SmartMeter/`. These paths retain [Huawei's original convention](https://www.photovoltaikforum.com/core/file-download/318530/#page=77) for existing consumers. **Under `/Diagnostics/SmartMeter/`, positive power means export and negative means import.** The diagnostic counters stay cumulative for every period. Meter values are independent of the PV power correction factor and inverter phase override.

| Path | Meaning |
| --- | --- |
| `State`, `LastUpdateTimestamp` | Driver state and Unix time in seconds of the current sample |
| `Status`, `Type`, `ModelDetection` | Huawei codes for offline/online (0/1), single/three-phase (0/1) and identifying/match/mismatch (0/1/2) |
| `Power`, `ReactivePower`, `PowerFactor`, `Frequency` | Total W, var, signed power factor and Hz |
| `L1/Voltage`, `L1/Current`, `L1/Power` | V, A and W for L1, with equivalent paths for L2 and L3 on three-phase meters |
| `L1L2/Voltage`, `L2L3/Voltage`, `L3L1/Voltage` | Line-to-line voltages in V |
| `Energy/Export`, `Energy/Import`, `Energy/Reactive` | Cumulative exported and imported energy in kWh and reactive energy in kvarh |

After a successful PV poll, the driver reads all 39 registers from `37100` through `37138` in one FC03 request on the existing connection. It polls at most once every five seconds during normal operation. Slower inverter polling also slows meter updates. A timeout on the shared connection can delay the next PV poll.

`State` starts at `waiting`. Check for `online` or `partial` before using measurements. A partial sample leaves invalid fields empty. The driver clears measurements and the timestamp on `offline`, `identifying`, `mismatch`, `unavailable` or `read-error`, then waits 60 seconds to retry. Firmware that rejects the full block reports `read-error`. Loss of the inverter connection clears all meter values and sets `inverter-offline` until the next successful PV poll.

---

## Shadow Mode

Shadow Mode compares two ways to avoid exporting power at the Huawei Smart Meter. It uses the driver's existing three-phase inverter and meter readings. It adds no Modbus requests, sends no inverter commands, leaves ESS settings unchanged and never exposes `/Ac/PowerLimit`. Results are read-only local D-Bus diagnostics. The GX and VRM panels stay unchanged.

The mode is **off by default**. With Smart Meter mode `1` or `indicators` already enabled, use the following command on a GX running this version of the driver.

```bash
sh /data/dbus-huaweisun2000-pvinverter/configure.sh --shadow-mode 1
```

Use `--shadow-mode 0` to disable it. Changing `/Settings/HuaweiSUN2000/ShadowMode` restarts the driver. If Smart Meter monitoring is off, Shadow Mode reports `meter-disabled` and leaves the meter off.

Inspect `/Diagnostics/Shadow/` on `com.victronenergy.pvinverter.sun2000` in `dbus-spy`. **Positive grid power means import and negative means export** here and in the replay CSV. All powers are in watts.

| Path | Meaning |
| --- | --- |
| `State`, `LastUpdateTimestamp` | Use estimates only while `active` and within 12 seconds of the sample's Unix timestamp |
| `Generation`, `MaxPower`, `DeviceStatus` | AC output, inverter maximum from register 30075 and Huawei status for this sample |
| `GridPower`, `L1/GridPower`, `L2/GridPower`, `L3/GridPower` | Total and individual grid flows at the meter |
| `LimitingPhase` | Phase with the lowest signed grid power, numbered 1–3 |
| `Total/RequiredReduction`, `PerPhase/RequiredReduction` | Site-wide reduction needed to remove export. It can exceed the available Huawei generation. |
| `Target`, `Limit`, `Reason` under each strategy | Instantaneous target, simulated limit after the hold and decision reason |
| `Reduction` under each strategy | Current generation above the simulated limit, floored at zero |
| `RampSlowSeconds`, `RampFastSeconds` under each strategy | Ideal time to reduce output at 0.5%/s and 5%/s of `MaxPower`. These times exclude communication and response delays. |

**Total** adds the signed grid total to measured generation. **PerPhase** adds three times the lowest signed phase flow to generation. Both calculate a single inverter target rounded down to whole watts between zero and `MaxPower`. Each simulation tightens its limit immediately and requires 30 seconds of sustained headroom before increasing it.

The estimate assumes symmetric changes on all three phases, with loads, batteries and other producers holding steady. It describes conditions at the Huawei meter. Its location can differ from the ESS grid measurement point. The model neither reads ESS requests nor provides island protection.

Each pair requires an online three-phase meter, positive three-phase PV output, a valid inverter maximum and status 512 or 513. The meter reading must complete within three seconds of the start of the PV poll. The total must agree with the phase sum to within the greater of 5 W or 1% of the sum of absolute phase powers. Between meter polls the last pair keeps its original timestamp. Invalid or expired readings clear estimates and reset both holds on the next update.

### Victron source and battery diagnostics

With both Shadow Mode and meter monitoring enabled, the driver also reads [GX D-Bus values](https://github.com/victronenergy/venus/wiki/dbus) asynchronously every two seconds. It uses the active BMS and VE.Bus services selected by the GX and expects three Quattro phases and exactly two connected solar chargers with distinct device instances. The original Total and PerPhase comparisons remain independent of these additional inputs.

Inspect `/Diagnostics/Shadow/Victron/` for this separate estimate. All fields are read-only. The model uses the configured Huawei `Position` (0 for AC-In 1, 1 for AC-Out, 2 for AC-In 2). It checks the GX source against the active VE.Bus input and the configured role of that input.

| Fields | Meaning |
| --- | --- |
| `Mode`, `Source`, `ActiveInput`, `AcInput1`, `AcInput2`, `Position` | Detected operating mode, source code, selected input, input roles and PV location |
| `EssMode`, `Hub4Mode`, `BatteryLifeState`, `GridSetpoint`, `DynamicEssActive`, `DynamicEssError` | ESS settings and Dynamic ESS status. The model does not read the scheduler's requested power. |
| `Soc`, `Voltage`, `BatteryPower`, `ChargeCurrentLimit`, `VebusChargeCurrentLimit` | State of charge (%), battery voltage (V), signed battery power (W) and BMS and VE.Bus charge ceilings (A) |
| `Mppt1/Power`, `Mppt2/Power`, `MpptPower` | Individual voltage × current and total DC solar power. Check each `Instance` to identify the charger. |
| `L1/InputPower`, `L1/OutputPower` and equivalents for L2 and L3 | Signed Quattro input and output power |
| `ChargeBudget` | Estimated AC charging allowance in watts, using the lower of the VE.Bus ceiling and the BMS ceiling after DC solar. Both current limits use battery voltage. The allowance is zero at 100% SOC and never negative. |
| `State`, `Reason`, `MeterState`, `Watchdog`, `LimiterReason` | Decision, explanation, meter pair status, Huawei freshness and rise hold |
| `Generation`, `Target`, `Limit`, `Reduction` | Huawei generation used, instantaneous target, simulated limit and reduction in watts |
| `LastUpdateTimestamp`, `SampleAge` | Unix time of the GX poll and age of the Huawei sample used in seconds. GX poll time does not establish the age of the device's own sensor reading. |

- **Grid** uses the Huawei meter pair and selects Total or PerPhase from `Hub4Mode`. It subtracts the positive grid setpoint and any battery charging above the calculated allowance including DC solar. A negative setpoint gives no extra export allowance. External ESS control, an ESS error or a missing meter pair clears this estimate.
- **Island** uses AC-Out PV only. Estimated demand equals Huawei generation plus the signed sum of Quattro outputs. The target adds the charge budget. This calculation can continue during a meter outage. It assumes no other AC producer and ignores conversion losses.
- **Generator** simulates an immediate zero target for PV on the same bus, even without meter data. `Backfeed` sums reverse flow on individual generator phases so forward flow on another phase cannot hide it. A disconnected PV input reports `separate-input` and has no target.

Missing or inconsistent source data, an invalid required measurement or a GX poll older than five seconds clears the estimate. A failed Huawei read or more than 12 seconds without a fresh reading invalidates the limit even during a Modbus retry. Grid and island estimates require two distinct aligned samples at startup, after a fault or on a source change. New samples must match GX data within three seconds. A tighter synchronized target takes effect immediately. Increases require 30 seconds of sustained headroom. The watchdog only clears diagnostics. It cannot restore a physical inverter limit, prevent backfeed or protect an islanded installation.

Run the synthetic transfer scenario offline for AC-Out and AC-In 2 respectively. These commands use no D-Bus or Modbus connection.

```bash
python3 -I -S tools/simulate_victron_shadow.py
python3 -I -S tools/simulate_victron_shadow.py --position 2
```

### Capture and replay samples

While Shadow Mode is active, the optional GX utility reads the entire diagnostics group in a single D-Bus call per poll. Its CSV covers only the two meter-based comparisons. It prints only new pairs to standard output and stops on an inactive or stale reading. The driver keeps no Shadow Mode history on disk.

```bash
python3 /data/dbus-huaweisun2000-pvinverter/tools/capture_shadow.py --samples 12
```

Save the output outside the repository. To replay a file offline from the repository root, run `python3 -I -S tools/replay_shadow.py /path/to/samples.csv`. Omit the path to read standard input. Timestamps must be positive and strictly increasing in seconds. Replay starts with fresh holds, so it cannot reconstruct decisions from before the capture began.

```csv
timestamp,pv_w,max_w,device_status,grid_w,l1_w,l2_w,l3_w
100,12000,30000,512,0,-1000,0,1000
105,,,,-700,200,-800,-100
```

In the first example, **Total** allows 12 kW and **PerPhase** allows 9 kW. The 3 kW reduction would take 20 s or 2 s at the two modeled rates. In the second row only meter readings are available. Leave all three inverter fields blank for `meter-only` replay. The model reports required reductions of 700 W and 2,400 W, clears the holds and leaves inverter limits and times empty.

---

### Extended capture and offline replay

With Shadow Mode running, use `tools/capture_shadow.py --extended` on the GX to stream one JSON object per second. A single D-Bus read supplies PV inputs, the last meter pair, GX inputs and the driver's estimates. The capture excludes serial numbers and connection details. It records D-Bus outages explicitly. No Modbus requests are added. The original CSV format remains the default.

Capture about a day with the following command. Stream stdout to storage with enough free space outside the repository. At one record per second the output can reach hundreds of MB. The driver never starts recording automatically.

```bash
python3 /data/dbus-huaweisun2000-pvinverter/tools/capture_shadow.py --extended --samples 86400
```

Replay the saved file on a development machine. Use a new path for the optional trace.

```bash
python3 -I -S tools/replay_victron_shadow.py /path/to/day.jsonl
python3 -I -S tools/replay_victron_shadow.py /path/to/day.jsonl --device-ttl 30 --pump-w 3000 --trace /path/to/decisions.jsonl
```

Replay validates meter pairs and recomputes both strategies using the GX source, battery, MPPTs and phase readings. It starts with fresh holds. Capture time, GX poll time and sample time are distinct. Missing data and gaps over five seconds break the integration interval. Check `covered_s` for each mode and `compared_s` for shared coverage. Nighttime, recovery and unavailable samples can reduce coverage.

- `curtailed_wh` integrates measured generation above each modeled limit, holding the previous value between valid observations. `extra_per_phase_wh` compares the same valid intervals only. These estimates assume unchanged site flows and immediate compliance with the limit. They cannot reconstruct solar power that the inverter already curtailed.
- `commands` includes `renewals`. The offline ESS planner assumes one-second confirmation, a fresh session after gaps and a configurable hypothetical device timer. The optional trace lists proposals and reasons. Counts exclude recovery traffic outside valid intervals.
- Check battery charge and discharge energy, DC solar energy and time with zero charging budget. `--pump-w` also models removal of a constant balanced load already included in the readings. Use a segment where that load is known to be running. The meter cannot identify heat pump consumption by itself.

### Capture quality and delayed response

Extended Shadow records include read-only timing fields under `/Diagnostics/Shadow/`. `PvStartTimestamp` estimates the start of the paired inverter read including retries. `MeterTimestamp` identifies the meter observation. `Victron/GxTimestamp` retains the fractional GX poll time across refreshes and `Victron/PairTimestamp` identifies the pair used by that evaluation. These are driver timestamps in Unix seconds. The devices can sample internally at different times. No extra Modbus reads are needed.

Grid calculations require a new PV and meter pair and a GX observation within a common three-second window. A repeated evaluation may retain the last decision without advancing a rise hold. Incomplete or inconsistent new timestamps invalidate a replay pair. Older recordings use meter time for the PV observation and the original GX time. They cannot recover missing fractions, poll starts or intervening decisions. Inspect `quality.stale_reasons` for expired, future, invalid, repeated or misaligned observations. Older stale records count as `unclassified`. The keys in `quality.limit_mismatch_reasons` give the recorded and replayed limiter reasons in that order.

See [Compare two saved days](docs/offline-checks.md#compare-two-saved-days) for a before-and-after summary of replay agreement, generating time, timing and trial exclusions.

#### Investigate grid export

Run [shadow_export.py](tools/shadow_export.py) on a completed local recording. Supply the saved trial directory whenever a trial took control during the capture.

```bash
python3 -IS tools/shadow_export.py samples.jsonl.gz --trial-dir ./saved-trial > exports.json
```

The tool selects the nearest eligible GX reading for each distinct meter update on grid input 2. It rejects conflicts and meter/GX time differences over one second. Gaps, trial windows and invalid samples break continuity. `episodes` counts contiguous export runs and `above_episodes` counts runs where export exceeds measured Huawei power. A negative grid reading denotes export. Negative battery power denotes discharge. A negative sum of Quattro inputs denotes reverse flow at that boundary.

Signals can overlap. `load-drop` requires a fall of at least 200 W between adjacent observations. `delayed-response` also requires discharge and a recovery of at least 200 W in both grid and battery power at the next observation. These are diagnostic thresholds only. The signed residual is meter power minus summed Quattro inputs, plus Huawei generation for AC-In 2. Other loads, meter accuracy and asynchronous sampling all affect it. Concurrent battery discharge and MPPT generation alone cannot establish which source supplied an export.

#### Check replay coverage and dynamics

Replay reads plain JSONL and multi-member gzip files such as the GX recorder's `samples.jsonl.gz`. Use a completed local copy. A corrupt or truncated gzip member fails the run. An intact prefix can still be incomplete, so check the sample count and duration against the recording window.

```bash
python3 -I -S tools/replay_victron_shadow.py /path/to/samples.jsonl.gz --dynamics
python3 -I -S tools/replay_victron_shadow.py /path/to/samples.jsonl.gz \
  --dynamics --gradients 0.5 1 2 5 --response-delay 2 --readback-delay 1 --deadband-w 100
python3 -I -S tools/simulate_shadow_stability.py
python3 -I -S tools/simulate_shadow_stability.py --scenario imbalance --device-ttl 30
```

**Read the `quality` section first.** It counts captured states and reasons separately from gaps over five seconds. It reports the observed age and update interval (95th percentile and maximum) of PV, paired meter and GX samples. These times include polling and capture delays. They cannot isolate Modbus latency.

- `live_estimate_s` counts intervals between consecutive fresh GX estimates with numeric target, limit and reduction in the same operating context. `longest_without_estimate_s` includes the time between the last good observation and recovery. Nighttime can contribute to this interval.
- `comparable_s` also requires an independent replay using the recorded ESS mode. It starts with empty history, so initial recovery can reduce coverage. `matching_rows` counts exact matches across all three values. Inspect `first_mismatch_timestamp`, `mismatches` and `max_error_w` if the results diverge. A match only verifies the computation on captured inputs.

**Compare the two policies under `dynamics.grid`.** The optional model runs the existing ESS planner for Total and Per Phase with a simulated register, delayed AC response and a balanced PV inverter. It uses the instantaneous targets. The original ideal estimates and `--trace` stay separate. Each continuous grid segment starts at the rated ceiling. Gaps, invalid samples and source changes break the segment. Island and generator intervals are excluded from grid energy totals.

| Parameter | Simulation default |
| --- | --- |
| Rated ramp per second | 0.5%, 1%, 2% and 5% |
| AC response delay | 2 s, with changes queued in dispatch order |
| Register readback | 1 s, with a 3 s confirmation window |
| Device timer | 10 s, configurable with `--device-ttl` |
| Small increase threshold | 100 W, configurable with `--deadband-w` |

These values are hypotheses. The baseline includes the planner's existing 30 s rise hold and command grouping. The guarded policy passes reductions through, holds increases while modeled power exceeds the last dispatched limit and requires 60 s of persistent headroom for small increases before the ordinary rise hold. Both policies retain renewals. Check `unconfirmed_s` and `expiries` before interpreting results.

The one-second model holds the last paired readings between observations. It treats measured PV as the available power and keeps other site flows fixed. Each watt curtailed adds one third of a watt to each phase's signed grid power. The replay cannot recover unavailable solar potential or predict a change in Quattro dispatch. `net_export_wh` uses the signed three-phase sum. `phase_export_wh` sums exports before offsetting imports on other phases. `additional_import_wh` measures extra net import relative to the input flows. Compare only matching coverage.

**Stability scenarios.** The CSV simulator uses five minutes each of heat pump cycling, clouds, phase imbalance and two MPPTs sharing a battery charge budget with AC. The 9 kW pump step is synthetic. The default matrix contains 64 cases. `commands` includes both setpoint changes and renewals. `reversals` counts changes of direction in dispatched limits. `output_reversals` also includes weather-driven output changes of at least 1 W. A lower count can come at the cost of higher imports. These simulations run locally and cannot enable control on a GX.

#### Daily Total and Per Phase comparison

Use a completed **local copy** of the extended capture. The optional trial directory contains a copy of `controller.log`. No connection to a GX is opened.

```bash
python3 -IS tools/replay_victron_shadow.py samples.jsonl.gz --daily --device-ttl 90 --gradients 0.5 --trial-dir ./trial
python3 -IS tools/replay_victron_shadow.py samples.jsonl.gz --daily --device-ttl 90 --gradients 5 --trial-dir ./trial --table
```

Read the JSON `daily` section or use `--table` for the Ukrainian summary. The existing top-level strategies remain the ideal reference. The daily model uses one ramp (default 0.5%/s), the source recovery policy, a 30 s grid rise hold, queued AC response, one-second simulation ticks and a balanced inverter. The default timer is 10 s. Use separate invocations to compare slopes.

- Check UTC timestamps, span, gaps and `grid_compared_s`. The report uses the supplied time range without extrapolating a partial day. It separates zero generation and idle rows, bus outages, invalid observations and excluded sessions. Intervals over five seconds break continuity. A complete one-second capture has about 86,399 s between its first and last samples.
- Only grid intervals covered by both strategies contribute to energy. Phase exports are measured before offsetting other phases. Estimated commands, renewals and entries into protective states include usable island and generator samples. A break in coverage starts a new segment at the assumed ceiling. No commands or energy are inferred inside the break.
- `max_settling_s` measures virtual time from a binding cut to the first tick at its cap. Superseded, interrupted and unfinished reductions are counted separately. No completed cut yields a blank. These times do not measure Huawei latency.
- A test worker excludes the preceding ready event through monitor recovery, including straddling intervals and cached pairs. An unfinished takeover excludes the remaining capture. A controller waiting for sunlight excludes nothing. Without the trial log, overlap is unknown.

## Power control diagnostics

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

### Power control preview for Venus OS 3.90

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

The demos use synthetic 30,000 W, AC-In 2 and Total values. The snapshot option uses a saved [Venus inventory](tools/venus_snapshot.py) with the `power_panel` section and its recorded GX language. Older inventories and Shadow Mode logs lack this section. Open the generated HTML in a browser to inspect the values and expand the diagnostic codes. The page has no live connection, scripts or controls for applying changes.

## Updating

```bash
sh /data/dbus-huaweisun2000-pvinverter/restart.sh
```

---

## Uninstall

```bash
sh /data/dbus-huaweisun2000-pvinverter/uninstall.sh
rm -r /data/dbus-huaweisun2000-pvinverter/
```

---

## Screenshots

### New UI

![New UI Main Overview](img/new-ui/main-ui-1.png)
![New UI Details](img/new-ui/main-ui-2.png)
![New UI Settings](img/new-ui/main-ui-3.png)

### VRM Portal

![VRM Portal Main Page](img/vrm/vrm-01.png)
![VRM Portal Devices Page](img/vrm/vrm-02.png)

---

## Inverter status and communication

The driver reads [Huawei device status](https://www.photovoltaikforum.com/core/file-download/318530/#page=21) with the live measurements. If the extended block is unsupported, it tries the original power range and a separate status read. The driver exposes the raw value at `/Diagnostics/DeviceStatus` and a description at `/Status`.

The following mapping to [Victron PV inverter codes](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters) is a driver convention. Both `/StatusCode` and the existing `/Ac/StatusCode` use it.

| Huawei state | Victron code |
| --- | --- |
| Starting | 0 |
| Running, including limited output and self-derating | 7 |
| Standby or a non-fault shutdown | 8 |
| Fault, OVGR, communication shutdown or rapid cutoff | 10 |
| Unavailable register, unknown state or no equivalent | 99 |

Before the first successful poll and after a connection failure the numeric status paths are invalid. Check `/Connected` to distinguish a lost GX connection from a reported inverter shutdown. For example, both normal on-grid operation (512) and power-limited operation (513) map to 7.

The client checks the transaction, protocol, unit ID, function and decoded payload size on holding-register reads. Mismatched replies invalidate the session. Configure the unit ID actually returned by the inverter, including when using unit 0.

---

## Troubleshooting

- No data in VRM: verify Modbus host, port `502`, unit ID, and network reachability from the GX device.
- Service restarts: run the module manually and inspect `tail -f /var/log/dbus-huaweisun2000/current | tai64nlocal`.
- Browser Remote Console and VRM can still differ from local GX `gui-v2` behavior because the browser UI is rendered from the upstream compiled web app.
- See [Issues](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/issues) and [Discussions](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/discussions) for known hardware-specific cases.

---

## Development

The [offline write budget experiment](docs/write-budget.md) measures the battery
discharge added by limiting Modbus commands. It compares unrestricted dispatch,
the original rolling budget and two battery-aware policies on the same inputs.
The offline comparison accepts a change only if discharge falls without
increasing export or write counts. Use `--recovery-percent 0` to isolate
savings at the original allowances.
It can also replay a pinned, separately supplied kcbam limiter.

### Simulate ESS power limits offline

Run the built-in 30 kW example from the repository root with Python 3.12 or later.

```bash
python3 tools/simulate_power_limit.py --step-watts 300
```

The simulator has no D-Bus or Modbus connection. The driver remains read-only toward the inverter and does not advertise `/Ac/PowerLimit`. The output describes proposed limits only. Actual inverter response, register expiry, write frequency and grid export require separate testing.

To replay your own events, save a CSV file such as `trace.csv` with strictly increasing whole seconds. An empty request is silence, a repeated value renews the request, and zero requests zero watts. An empty ceiling keeps the previous external limit.

```csv
second,request_watts,ceiling_watts
0,5401,
5,3000,
10,6500,
30,6500,
45,,5100
50,6500,
60,,9000
```

```bash
python3 tools/simulate_power_limit.py trace.csv --max-watts 30000 --step-watts 300 \
  --hold-seconds 30 --timeout-seconds 60 --fallback-watts 30000
```

The model rounds down to the configured step (default 1 W), applies reductions immediately and holds increases for 30 seconds by default. It returns to the simulated fallback after 60 seconds of silence at most, always respecting the external ceiling. In this example, the first request produces 5,400 W and the final fallback at second 110 is capped at 9,000 W. The CSV output includes each input event, intervening changes and expiry. `changed=1` marks a change in the proposed setpoint.

### Compare three-phase limits for Venus OS 3.90

The [Victron 3.90 beta notes](https://community.victronenergy.com/t/venus-os-v3-90-beta19-available-for-public-testing/63281) describe limiting PV based on the least loaded phase. This offline example assumes a full battery, no other sources and a symmetric three-phase inverter. It generates one total request in watts for the [PV inverter D-Bus interface](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters). The phase loads are synthetic inputs. The production driver and Smart Meter never participate.

```bash
python3 -I -S tools/simulate_venus_ess.py --regulation total
python3 -I -S tools/simulate_venus_ess.py --regulation per-phase --gradient 0.5
python3 -I -S tools/simulate_venus_ess.py --loads 3000 4000 5000 --gradient 5
python3 -I -S tools/simulate_venus_ess.py --scenario disconnect --ceiling-watts 11000
```

With 12 kW of available PV and the default 30 kW rating, the two example requests give these steady flows. Positive grid power means import.

| Regulation | Total request | L1 grid | L2 grid | L3 grid |
| --- | ---: | ---: | ---: | ---: |
| Total, sum of loads | 12 kW | −1 kW | 0 kW | +1 kW |
| Per phase, three times the smallest load | 9 kW | 0 kW | +1 kW | +2 kW |

Each CSV row samples the model **before** any proposed command that second. `request_watts` is the incoming ESS value, `target_watts` includes the independent ceiling and hold, and `command_watts` is blank unless the simulator proposes a change or renewal. `readback_watts` is the last observed limit. `model_limit_watts` and `model_power_watts` show the simulated inverter even during a link outage.

- `silence` (default) repeats the same ESS value every 5 seconds through second 20. Each repetition renews the 60-second ESS deadline. With the default 10-second device timer the last device renewal is at second 70. The planner proposes release at second 77 to allow up to three seconds for confirmation by second 80.
- `disconnect` removes feedback during seconds 21–35. The planner discards the old request and ignores the one at second 25. `late-disconnect` drops the link one second before the ESS deadline.
- `lost-ack` suppresses command acknowledgements while allowing readback. `refusal` leaves the device limit unchanged. The planner tolerates the previous reading for up to three seconds by default. An unrelated limit or a missed confirmation deadline blocks commands, including after a simulated restart.

#### Dongle delays and recovery

```bash
python3 -I -S tools/simulate_venus_ess.py --ack-delay 0.4 --readback-delay 2 --response-delay 1.5
python3 -I -S tools/simulate_venus_ess.py --scenario lost-ack --confirmation-seconds 4
python3 -I -S tools/simulate_venus_ess.py --scenario reboot --retained-limit --ceiling-watts 11000
python3 -I -S tools/simulate_venus_ess.py --scenario hang --retained-limit
python3 -I -S tools/simulate_venus_ess.py --scenario conflict
```

All three delays are in seconds from the proposed command. `ack_elapsed_s` reports an acknowledgement at the next observable tick. Limit readback follows the configured delay, rounded up to at least the acknowledgement time. A separate delay precedes the linear power ramp. Renewing an unchanged limit keeps the ramp running. The defaults are a zero-second acknowledgement, one-second readback and zero ramp delay.

Choose the assumed duration of register 42019 with `--device-ttl` (10, 30, 60, 90 or 120 seconds). Use `--retained-limit` to model a device that keeps the cap until explicitly released. These options describe hypothetical behavior. They never set a register.

```bash
python3 -I -S tools/simulate_venus_ess.py --device-ttl 90 --scenario late-disconnect
python3 -I -S tools/simulate_venus_ess.py --device-ttl 60 --scenario late-disconnect --retained-limit
```

The ESS deadline stays at 60 seconds after the last accepted request. Shorter device timers can be renewed up to the last instant that still permits expiry at this deadline. With a longer timer the planner renews an unchanged cap only on a fresh request that would outlast the current timer. For a 60-second device timer, the planner rejects a tighter request during an outstanding change if applying it later would extend the device lease beyond the deadline. Retry after readback.

#### Release timing and small changes

Both ESS tools reserve the confirmation window for release (default 3 s). With continuous feedback this can relax the cap up to 3 seconds early. A fresh request on the release tick takes priority. An earlier held increase must leave time for both confirmations. A command acknowledgement alone cannot confirm release. Use `--release-margin 0` to reproduce dispatch at the deadline and `--confirmation-seconds` to change the allowed feedback delay.

The CSV columns `deadline_second`, `confirmed_second` and `fallback_state` track the last accepted request. `pending` means the model is waiting for readback, `overdue` means the deadline has arrived without a matching reading, and `unknown` covers unavailable or untrusted feedback. `on-time` and `late` refer to verified readback of the independent ceiling. In the 90-second example above, one-second readback confirms release at 78, before the outage at 79–80. With `--readback-delay 3`, the outage hides confirmation. Two readings after reconnection verify recovery at 82, which is late. These are virtual timestamps, not a guarantee during a real outage.

For rapid decreases of up to 0.1% of rated power per sample (30 W at 30 kW), the planner can request a slightly lower limit to cover the following small steps. The default `--min-interval 3` allows up to 60 W extra reduction on a grouped request. A stable target can reclaim that headroom after the 30-second rise hold. A zero request, a larger drop, recovery or a required timer renewal bypasses grouping. The interval is a grouping window, not a hard limit on all traffic. With 60 consecutive requests from 9,000 to 8,941 W, the default 10 s device timer and 1 s feedback, the first minute contains 13 simulated commands including renewals. With `--min-interval 1` it contains 60.

An independent simulated watchdog takes over after three missed driver heartbeats in `hang`. In `reboot` the simulated GX is unavailable at seconds 21–35. The ESS simulation preserves an in-memory JSON record across planner replacement. A recovery record stays eligible for the longer of 60 seconds and the device timer plus 10 seconds since dispatch. This extra time only permits verification and rollback. An unexpected limit, invalid record or conflicting owner blocks new commands. A fresh ESS request is needed after recovery.

#### Simulate a single timer trial and five-register recovery

```bash
python3 -I -S tools/simulate_timer_trial.py --device-ttl 90
python3 -I -S tools/simulate_timer_trial.py --device-ttl 90 --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario hang --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario reboot --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario restart --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario conflict
```

This second simulation starts with a single 5,400 W cap at 6,000 W generation. There are no ESS renewals. The default `observe` scenario waits at least 120 simulated seconds and at least 30 seconds beyond the selected timer (default 90 s). JSON output separates the modeled device release time from recovery actions and final verified values.

A private temporary file holds the initial registers, target, timer and release attempts. In `reboot` the watchdog reloads this file after loss of all controller state. In `restart` it restarts after the first release, before confirmation. Each step needs two consecutive matching snapshots. The model restores 40126 first if still limited, then 42019 and 42014, and verifies all five registers including unchanged 40125 and 42017. A missing confirmation cannot trigger a duplicate attempt. In `conflict` a third party changes the cap during the outage and recovery stops. The temporary journal is removed when the simulation finishes.

Both simulations run offline. They install no watchdog on the GX. Matching numbers alone cannot establish ownership on real equipment. These models cannot validate grid protection, off-grid operation or behavior on a specific firmware.

#### Analyze a local daylight trial

For a 90-second trial with up to three attempts, use the [whole-day evidence check and chart](docs/offline-checks.md#check-the-90-second-trial). An individual attempt cannot establish whether earlier attempts were cleared to retry.

The analyzer detects the trial from files in a local copy. Keep captures from different runs in separate directories outside the repository.

```bash
python3 -I -S tools/analyze_ess_trial.py /path/to/timer-copy
```

For a single timer trial include `controller.log`, `summary.json`, `T.plan`, `T.result`, `T.restored`, `T.42014`, `T.42019` and `T.40126`. The analyzer compares the command record, timed power and limit samples, configuration reads and rollback events. It reports these results separately under `legs.T`.

- `timer_alignment` is `consistent`, `early`, `late`, `retained` or `inconclusive`. Two readings of the original limit after a confirmed reduction and before rollback support an unassisted return. `first_normal_interval_s` bounds that transition relative to dispatch. Timing alone cannot prove what caused the return.
- `cerbo_release` identifies an explicit watt-limit rollback. The before and after power medians provide context because available generation can change independently of the cap.
- `registers_restored` requires matching initial and final values, three logged checks and a completed recovery record. Check `issues` for inconsistent evidence. Missing readings, gaps longer than 6 s for power, 8 s for limits or 25 s for configuration, or a pending restoration prevent a positive timer verdict. Timer trials produce no calibration profile.

The `hypotheses` field compares four idealized 42019 clocks using only validated T observations. It assumes continuous polling, immediate register visibility at expiry and no competing writer. The observation window starts at dispatch. An accepted write can occur anywhere up to the acknowledgement. The analyzer bounds the longest possible gap from one read's start to the next read's completion and checks restoration independently.

| Evidence before rollback | Compatible models | Replay for a complete copy |
| --- | --- | --- |
| Return interval overlaps the expected expiry window | `write` | 6 cases |
| Reduced limit still observed past the latest expiry | `read`, `disconnect`, `retain` | 18 cases |
| Earlier or later return outside the window | None under these assumptions | All 24 for investigation |
| Incomplete log, pending restoration or excessive polling gap | No exclusion | No replay on analyzer errors |

Use `run_venus_test tools/simulate_dongle_timers.py --trial /copy` with a **synthetic or private offline copy** mounted read-only at `/copy` in the isolated container below. Add `-v "$trial_copy:/copy:ro"` to the Docker invocation. The emulator uses the trial's timer and target in each of the six standard scenarios per selected model. It never replays device identifiers or real traffic. A model matching a trial cannot establish a hardware guarantee. An unchanged limit under polling leaves three different explanations.

**A/B gradient trials**

Use a copied directory containing `controller.log`, `summary.json` and the `.plan`, `.result` and `.restored` files for both A and B. The tools only read these files. Keep site data outside the repository.

```bash
python3 -I -S tools/analyze_ess_trial.py /path/to/copy
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg A
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg B --scenario disconnect --retained-limit
```

The analyzer expects the 30 kW trial with a 10% reduction, gradients of 0.5 and 5%/s and initial raw values `40125=1000`, `40126=30000`, `42014=0`, `42017=500`, `42019=0`. The JSON report checks each restoration record against its plan, checks the pairing window and compares the return to baseline. It reports the write acknowledgement, first matching limit read, first power drop of at least 3% of baseline and two consecutive samples within 1% of baseline around the target. Overlapping arrival intervals give an inconclusive comparison.

Check `issues` and `profiles` before using the results. Incomplete or inconsistent evidence prevents calibration. For each usable leg, the analyzer fits a delay at the configured slope using sample completion times. It skips profiles without an intermediate power measurement or with a root mean square error above the target tolerance. The simulator uses the measured acknowledgement, first limit read rounded up to whole seconds and fitted delay. These estimates include polling latency. The simulator keeps the synthetic loads, independent ceiling and confirmation window.

#### Calibrate the offline Huawei model

Use [calibrate_huawei.py](tools/calibrate_huawei.py) to estimate the delay and rate **independently** from one completed 30 kW daylight trial. Run it once per archived directory. It reads the same A/B or T files described above and prints a JSON report without device identifiers. The CSV simulator rechecks the original copy on each run. Neither command contacts the installation or changes the driver.

```bash
python3 -I -S tools/calibrate_huawei.py /path/to/copy
# A fitted reduction with an explicit assumption for an unmeasured recovery
python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/copy --leg A --recovery-gradient 0.5
# A timer trial with enough measurements in both directions
python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/timer-copy --leg T
```

Read `issues` first. A/B calibration additionally requires the full controller log with seven baseline readings per leg, matching setup, acknowledgement, timestamps, power samples, rollback and recovery. Failure in either leg blocks the pair. A timer trial without qualifying generation produces no model. An unsuccessful return to baseline prevents a power fit even if the timer outcome is clear.

| Evidence | Meaning |
| --- | --- |
| `acceptance_window_s`, `ack_s`, `first_limit_read_s` | Dispatch is time zero. An acknowledged request could have been accepted at any point up to the reply. The first matching register read includes polling latency. |
| `down.motion_window_s`, `down.arrival_window_s` | Read windows bracketing movement outside the initial tolerance and arrival within the target tolerance. A single jump can put both events in the same window. |
| `down.fit`, `up.fit` | Apparent delay, W/s and percent of rated power per second, or `null`. Three untimed post-rollback readings only confirm recovery. A T trial can supply a rising trace after confirmed release and before rollback. Its time origin is the earliest possible release, reported in `up.origin_s`. |
| `timer` | The T analyzer's compatible clock hypotheses and observed return interval. A/B alone cannot identify the timer. |

The [fit](tools/huawei_ramp.py) allows each sample to occur anywhere between request and reply, with a tolerance of 1% of baseline power. It checks a flat baseline, linear transition and stable target against **all** those intervals. The reported bounds depend on this model and a stable solar input. An open upper speed bound is `null`. A point estimate requires at least three distinct intermediate levels spanning more than twice the tolerance, two final in-band readings and a feasible speed range within a factor of two and at most 100%/s. Midpoint regression selects a feasible rate and delay. Changes in irradiance and device caching can still affect the apparent response.

For sparse readings, use the following sensitivity check **only if** `down.nominal_delay_s` contains two bounds. Each run assumes the configured 42017 rate and one endpoint of the compatible delay interval. The example assumes 0.5%/s on recovery.

```bash
for bound in early late; do
    python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/copy --leg B \
        --nominal-bound "$bound" --recovery-gradient 0.5 > "B-$bound.csv"
done
```

The simulator logs assumptions to stderr. It rounds the first matching read up to a whole tick and applies the reduction delay once from dispatch. A missing recovery rate requires an explicit assumption. Recovery starts immediately in the simulation. Calibrated runs use the recorded timer duration for planning and assume the limit persists. Pass `--device-ttl` explicitly to explore assumed expiry. The existing `--trial` workflow is unchanged. These scenarios cannot establish physical protection or predict a different power range without further measurements.

#### Test `/Ac/PowerLimit` on a private D-Bus

The [test tool](tools/simulate_dbus_power_limit.py) runs the driver's PV service with an in-memory inverter and a second D-Bus connection acting as ESS. Each run creates and stops its own private daemon. Only this simulation exports a writable `/Ac/PowerLimit`. The installed driver, including Shadow Mode, keeps the path absent as required by the [Victron PV inverter interface](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters) for devices without active control. There is no switch to enable it on a GX.

Run from the repository root with the Venus image already cached. The container has only loopback networking, no host D-Bus socket and a read-only checkout.

```bash
run_venus_test() {
  docker run --rm --pull=never --network none --read-only --tmpfs /tmp --tmpfs /run \
    -v "$PWD:/workspace:ro" -w /workspace --entrypoint python3 \
    victronenergy/venus-docker:latest@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
    -B "$@"
}
run_venus_test tools/simulate_dbus_power_limit.py
run_venus_test tools/simulate_dbus_power_limit.py --available-watts 14000 --gradient 5 \
  --ceiling-watts 11000 --request 1 9000 --request 6 9000
run_venus_test tools/simulate_dbus_power_limit.py --ceiling-watts 11000 --retained-limit
run_venus_test tests/integration/check_smart_dongle.py
run_venus_test tests/integration/check_venus_ess.py
```

Each `--request SECOND WATTS` sends one `SetValue` call before that simulated second's poll. Second 0 is reserved for the initial sample. Supply at most one call per second. The default requests 9,000 W at seconds 1 and 6. The CSV comes from D-Bus reads on the client connection.

| Second | ESS request | Target | `/Ac/PowerLimit` | `/Ac/Power` | Event |
| ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 9,000 W | 9,000 W | 30,000 W | 12,000 W | Request accepted |
| 2 | — | 9,000 W | 9,000 W | 11,850 W | First matching readback |
| 6 | 9,000 W | 9,000 W | 9,000 W | 11,250 W | Same value renews the deadline |
| 21 | — | 9,000 W | 9,000 W | 9,000 W | Modeled generation reaches the target |
| 63 | — | 30,000 W | 9,000 W | 9,000 W | Release requested 57 seconds after the last call |
| 64 | — | — | 30,000 W | 9,150 W | Confirmed before the deadline at 66 |

- The limit is one total in watts across three phases. `SetValue` returns 0 for an accepted request, including zero watts. Invalid values and requests without usable feedback return 2. A repeated valid value renews the deadline even if it equals the current reading.
- `GetValue` reports simulated readback. The path is invalid before the first sample, during outages and recovery, and after a confirmation failure. Read-only `/Diagnostics/PowerLimit/` paths expose `RequestWatts`, `TargetWatts`, `CommandWatts`, `ReadbackWatts` and `State`. Commands only affect the model in memory.
- The shared model assumes one-second readback, a 30-second hold on increases, a 10-second device timer and a default 0.5%/s power ramp. The second example falls back to the independent 11,000 W ceiling. The timer and ramp are assumptions. This check does not run the Venus 3.90 ESS controller or establish Huawei firmware behavior.
- With `--retained-limit` the model ignores timer expiry. The third example confirms 11,000 W at second 64. Adding `--release-margin 0` delays confirmation to second 67, one second late.

The integration check covers D-Bus change signals, zero and repeated requests, invalid input, expiry, link loss, recovery and refusal. It also checks read-only Shadow Mode, capture and replay, GX language changes, the daily meter panel and slow polling. Expected warnings come from simulated polling failures.

#### Test with the Victron Venus OS 3.90 controller

The optional [controller check](tests/integration/check_venus_controller.py) starts Victron's **hub4control 1.4.6** from the [candidate feed](https://updates.victronenergy.com/feeds/venus/candidate/packages/scarthgap/cortexa53/) on a disposable Unix D-Bus. The [pinned package list](tests/integration/venus-3.90-beta22.sha256) pairs the AArch64 build with the Venus OS 3.90 beta22 version marker. This runs the controller binary with simulated settings, system, battery, grid meter, VE.Bus and PV hardware. It does not boot a Cerbo firmware image. The writable limit exists only in the lab. The test never imports GX settings or opens a Modbus connection.

Prepare an external directory on an ARM64 Linux Docker host or Apple Silicon with Docker Desktop and amd64 support. The Python test harness uses the cached amd64 Venus image, while the controller runs with its own AArch64 loader and libraries. Preparation needs Python 3.12+, bsdtar and zstd. Only the explicit `--download` step uses curl. Omit that flag to reuse verified IPKs in the cache. A rotating feed may no longer have the pinned files. Preparation fails on missing files or digest changes. No IPKs or executables belong in the repository.

```bash
lab=$(mktemp -d)
python3 -IBS tests/integration/prepare_venus_controller.py "$lab/cache" "$lab/root" --download
run_pv_controller() {
  docker run --rm --pull=never --platform linux/amd64 --network none \
    --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --read-only \
    --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
    -v "$lab/root:/venus:ro" --entrypoint python3 \
    victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
    -B tests/integration/check_venus_controller.py "$@"
}
run_pv_controller --position 2 --monitor
run_pv_controller --position 2
run_pv_controller --zero
run_pv_controller --mode 1 --seconds 48
run_pv_controller --mode 2 --seconds 48
run_pv_controller --mode 2 --seconds 48 --gradient 5
```

Each command prints JSON on stdout and controller logs on stderr. Position 1 means AC-Out and position 2 means AC-In 2. The site starts with a full battery, a 30 kW inverter generating 12 kW, phase loads of 2/3/4 kW, and a 50 W grid import setpoint. The check verifies the process behind each D-Bus call and compares the first request to the driver's Shadow Mode calculation.

| Scenario | Observed behavior on the beta22 fixture |
| --- | --- |
| Monitoring only | No limit path and no limit calls, even with `PvPowerLimiterActive=1`. That flag alone cannot confirm inverter control. |
| Total, AC-Out and AC-In 2 | First request 8,950 W, equal to the sum of loads minus 50 W. |
| Per Phase, AC-Out | First request 5,950 W, equal to three times the smallest load minus 50 W. |
| Zero load | Repeated 0 W requests renewed the simulated lease. |
| Controller stopped | With hardware expiry disabled in the model, the planner confirmed the 30,000 W register after 58 virtual seconds from the last processed request. This measures register recovery, not AC output recovery. |

The controller sent Double values roughly every five seconds. Subsequent requests changed with feedback and could include fractional watts. The planner rounds down, holds increases for 30 s and reports the simulated readback separately from actual modeled output. Poll timing can change subsequent values. In one 48 s Per Phase run at 5%/s, the modeled PV reached 7,750 W. L1 exported 583 W while the three phases together imported 1,250 W. The fixture holds loads fixed without Quattro phase balancing. These results establish D-Bus interoperability for the test adapter only. They cannot validate zero export, Huawei firmware response, island operation or physical fallback.

##### Close the loop with three simulated Quattros

Run these with the same shell function. Omit `--quattro` for the passive baseline. Add `--trace` to include one-second samples from startup through the last controller tick.

```bash
run_pv_controller --quattro --mode 1 --seconds 78 --gradient 5 --trace
run_pv_controller --quattro --mode 2 --seconds 78 --gradient 5 --trace
run_pv_controller --quattro --mode 2 --seconds 78 --gradient 0.5
run_pv_controller --quattro --monitor --position 2
```

The [three-phase model](tools/quattro_balance.py) consumes the controller's three `/Hub4/Lx/AcPowerSetpoint` commands. Following [Victron's multiphase regulation model](https://www.victronenergy.com/media/pg/Energy_Storage_System/en/multiphase-regulation.html), Total splits the requested conversion equally. Per Phase tracks each AC input independently and can transfer energy between phases through the common DC bus. With upstream PV, the grid meter sees PV production separately from VE.Bus input. The lab publishes updated AC inputs, outputs, meter readings, battery power and SOC on the private bus and checks the final values by reading them back.

The model assumes one 8 kW inverter and 140 A charger per phase, 95% efficiency each way, a 51 V DC bus, a 76.8 kWh battery starting full, a fixed 0 A charge limit, 320 A discharge limit and 20% SOC floor. These are simulation inputs. Conversion follows a complete three-phase command on the next one-second update. The lab falls back to pass-through after five seconds without a complete command. Neither timing is a measured Quattro response.

In JSON, `quattro.commands` lists the first tick for each command and its three targets in watts. Positive `grid_w` means import, positive `converter_w` means DC to AC and negative `battery_w` means discharge. The `flows` totals integrate samples 1 through the requested duration, excluding the virtual fallback test. Compare `phase_export_wh` with `net_export_wh` to see simultaneous import and export. Check `battery_discharge_wh` and `loss_wh` alongside any reduction in export. The shared DC bus can transfer power with zero net battery current. This grid-connected model omits reactive power, VE.Bus firmware dynamics, island protection and frequency control.

Example beta22 AC-Out runs with the same 2/3/4 kW load and full battery. Power values are the sample at 78 s. Energy columns cover the entire 78 s, including the initial surplus.

| Regulation | PV ramp | PV (W) | Grid L1 / L2 / L3 (W) | Net export (Wh) | Battery discharge (Wh) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Total | 0.5%/s | 8,570 | −857 / +143 / +1,143 | 12.92 | 1.26 |
| Per Phase | 0.5%/s | 5,839 | +200 / +225 / +226 | 12.75 | 30.01 |
| Total | 5%/s | 8,992 | −997 / +3 / +1,003 | 5.42 | 0.00 |
| Per Phase | 5%/s | 8,138 | +200 / +225 / +225 | 5.40 | 29.75 |

At 5%/s, Per Phase reduced the sum of individual phase exports from 25.06 Wh in Total to 5.48 Wh. Net export barely changed. Per Phase still exported on L1 during startup and drew energy from the battery while the PV limit recovered. The 50 W site setting and the controller's evolving phase targets are distinct. These samples capture a transient, so timing and final values can vary across runs.

##### Compare fixed and adaptive PV limit increases

The [response guard](tools/ess_feedback.py) runs only in the offline lab. The default remains a fixed 30 s delay. To compare policies with the stock controller, use the private `run_pv_controller` function above.

```bash
for hold in 3 5 10 15 30 adaptive; do
  run_pv_controller --quattro --position 2 --mode 2 --gradient 5 \
    --rise-hold "$hold" --seconds 78 --trace
done
```

Use position 1 for AC-Out, mode 1 for Total, gradient 0.5 for a slower ramp or 158 seconds for a longer observation. Compare runs with matching initial requests and timing. Controller scheduling can change the second request substantially. Check battery discharge, net export **and** individual phase exports over the same interval.

The adaptive experiment samples the modeled site before deciding on each tick. A higher limit needs a repeated ESS request, confirmed register, AC power at the limit, fresh grid and phase control data, unused simulated PV and sustained import margin. Invalid data, missing ticks, a change in topology or an ESS request gap over six seconds discard the accumulated evidence. Total uses net import. Per Phase uses three times the smallest signed phase import. The increase cannot exceed the ESS request, independent ceiling, available PV, observed margin above the site target or 2% of rating per step.

| Sustained discharge overlapping curtailed PV | Minimum observation |
| --- | ---: |
| At least 2,000 W | 3 s |
| At least 1,000 W | 5 s |
| At least 500 W | 10 s |
| At least 200 W | 15 s |
| Below 200 W | 30 s |

These thresholds are experimental. The controller must send a new request to raise the limit, so actual waits can be longer. Reductions bypass this delay. The lowest same-tick request wins in adaptive mode. Existing confirmation and watchdog rules still apply. In particular, the simulated 60 s device lease rejects a tighter request during pending readback and needs a retry. Expiry and recovery remain separate from normal increases.

`requests[].overlap` flags a request arriving before previous register or AC feedback settled. The trace also records the response at the following decision tick. `response.raises` lists the tick, observation window and new watt limit. `response.discharge_while_limited_wh` integrates the smaller of battery discharge and unused PV while AC output matches a confirmed limit. This is a diagnostic estimate. The simulation knows available sunlight exactly and assumes synchronous one-second measurements. Neither assumption has been validated on hardware. The experiment cannot guarantee zero export or protect an islanded system.

In one 78 s AC-In 2 Per Phase comparison at 5%/s, all six runs had the same second request (about 2,694 W). The shortest hold drew the least battery energy but exported more during recovery.

| Rise hold | Battery discharge (Wh) | Net export (Wh) | Sum of phase exports (Wh) |
| --- | ---: | ---: | ---: |
| 3 s | 51.99 | 4.913 | 5.395 |
| 5 s | 75.92 | 4.702 | 5.184 |
| 10 s | 89.92 | 4.597 | 5.079 |
| 15 s | 96.17 | 4.583 | 5.065 |
| 30 s | 101.86 | 4.583 | 5.065 |
| Adaptive | 81.36 | 4.583 | 5.065 |

In separate 158 s Per Phase comparisons, switching from 30 s to adaptive reduced battery discharge from 259.72 to 172.04 Wh on AC-In 2 and from 31.79 to 18.97 Wh on AC-Out. Net export was unchanged within each pair. AC-In 2 was still drawing 2.13 kW from the battery at the end. In a 78 s Total comparison, L1 export increased from 18.95 to 19.05 Wh despite identical net export. These are examples from the synthetic site, not settings for an installation.

##### Compare AC-In 2 and AC-Out rise policies

Use `--rise-hold placement` with `--quattro` in the private controller lab. The planner picks the policy from the modeled PV position. This option only affects the offline experiment. The default remains 30 s.

```bash
for position in 1 2; do
  for hold in adaptive placement; do
    run_pv_controller --quattro --position "$position" --mode 2 --gradient 5 \
      --rise-hold "$hold" --seconds 158 --trace
  done
done
```

Both policies retain the adaptive checks above. The placement experiment also reconstructs the current flow from synchronous VE.Bus data and compares it with observed AC input, grid and battery power. Missing or inconsistent measurements clear the rise history. A change of active input restarts observation. The trace reports `placement_room_w` at a settled limit and `invalid-placement` for a failed consistency check.

| PV connection | Additional check before raising the limit | Observation window for a 30 kW model |
| --- | --- | --- |
| AC-In 2 (position 2) | Require input 2. Bound the step by both measured VE.Bus input and commanded input after subtracting PV and the grid target. Total uses their respective sums. Per Phase uses three times each minimum. | From 600 W of overlapping discharge, use 3 s and average the lowest pending and latest ESS requests to smooth alternating demands. The latest request caps every rise. Below 600 W use the adaptive schedule. |
| AC-Out (position 1) | Reconstruct downstream loads and preview the three converters sharing a DC bus with zero charge allowance. Reduce the proposed step until predicted import meets the selected Total or Per Phase target. | Use 3 s from 600 W, 5 s from 200 W and 30 s below 200 W. |

The paired 158 s Per Phase runs below used matching request times and identical first two requests within each pair. The first request arrived at 5 s. The site started at 12 kW PV with 2 / 3 / 4 kW loads. Values show adaptive → placement in Wh.

| Connection | Ramp | Battery discharge | Net export | Sum of phase exports |
| --- | ---: | ---: | ---: | ---: |
| AC-In 2 | 0.5%/s | 53.20 → 51.52 | 12.833 → 12.833 | 15.172 → 15.172 |
| AC-Out | 0.5%/s | 35.54 → 33.86 | 12.750 → 12.750 | 15.072 → 14.016 |
| AC-In 2 | 5%/s | 163.70 → 145.11 | 5.417 → 5.417 | 5.938 → 5.938 |
| AC-Out | 5%/s | 18.12 → 12.53 | 5.404 → 5.404 | 5.477 → 5.477 |

AC-In 2 still drew 0.83 kW from the battery at the end of the 5%/s run. In an earlier 5%/s comparison with the first request at 4 s, discharge fell from 172.04 to 157.10 Wh on AC-In 2 and from 18.97 to 12.99 Wh on AC-Out. These transients depend on request timing and the depth of the initial cut. Compare policies within a pair only.

In a separate 78 s AC-In 2 Total pair at 5%/s, discharge fell from 14.10 to 10.70 Wh while L1 export rose from 18.694 to 18.765 Wh. The aggregate export remained 4.583 Wh.

The prediction assumes unchanged loads and VE.Bus targets during the step. It cannot prevent startup export or anticipate a sudden load drop. With `--zero` and a 5%/s ramp, all four placement and regulation combinations exported 28.33 Wh before PV reached zero. The controller requested zero and the planner made no rises. These grid-connected simulations do not validate island operation or hardware protection.

##### Dynamic loads, BMS limits and Huawei response

Use the same isolated controller lab with `--quattro` and either `placement` or `adaptive`. The [profiles](tools/ess_site.py) change inputs at integer seconds. The PV service reports actual modeled AC power. A cloud immediately caps output, while a return of sunlight still respects the current PV limit and ramp.

```bash
run_pv_controller --scenario house --quattro --position 1 --mode 2 \
  --rise-hold placement --gradient 5 --response-delay 2 --seconds 158 --trace > house.json
run_pv_controller --scenario bms --quattro --position 2 --mode 1 \
  --rise-hold placement --gradient 0.5 --response-delay 2 --start-soc 85 \
  --priority mppt --seconds 78 --trace > bms.json
python3 -IS tools/ess_response.py --report house.json
python3 -IS tools/ess_response.py --calibrate
```

- **House** starts at 2 / 3 / 4 kW. A balanced 6 kW pump starts at 16 s and stops at 46 s. L1 adds 3 kW at 32 s. Available PV falls to 2 kW, rises to 14 kW, then drops to 1 kW and recovers. At 90 s the load falls from 12 to 3 kW. Charging and 4 kW of MPPT become available before charge permission drops to zero.
- **BMS** starts at 14 kW of PV and a 200 A charge limit. At 5 s charging stops. Later events exercise 160 A and 40 A limits, 4 kW of MPPT, loss of BMS communication from 45 through 53 s, reconnection and a temporary discharge prohibition. During BMS loss the model assumes pass-through, zero MPPT and no battery exchange. It rejects rises and discards phase commands until fresh feedback returns. This is a lab assumption, not verified firmware behavior.

Dynamic runs default to 85% SOC. Use `--start-soc` from 20 to 100. The one-second model limits energy by SOC headroom, BMS currents at 51 V and the existing 320 A discharge ceiling. With `--priority mppt`, DC solar gets first use of the DC demand and charging budget. With `--priority ac`, rectified AC gets first use. Remaining DC solar is curtailed. A change in DC limits or MPPT availability resets the rise history. Check `events` for actual starting PV, peak export, energy and seconds above 1 W of net export per interval. Compare runs with matching request timing and initial conditions.

The [response analyzer](tools/ess_response.py) reads the trace independently of the injected delay and gradient. It separates acknowledgement, register confirmation, first AC movement and two consecutive samples within 10 W of the target. It uses interior increments for the ramp, excluding the first and last intervals. Settling time includes the step size and delay. Three or more consistent fits per direction earn `repeated`. Mixed fits withhold the aggregate rate. Superseded requests can have a provisional estimate excluded from the aggregate. A confirmed limit without measurable motion for 12 s is flagged as `no-response`. Missing samples, a moving baseline or changed sunlight invalidate the measurement.

`--calibrate` tests synthetic 9 kW steps in memory at 0.5, 1, 2 and 5%/s and a frozen AC response. These estimates are diagnostic only. The lab knows available sunlight and command timing. A read-only Shadow Mode capture alone cannot supply those inputs or verify an inverter's response.

In one set of 158 s house runs, the first ESS request arrived at 4 s. At 90 s the load fell from 12 to 3 kW. With a 5%/s ramp, a 2 s delay, 85% initial SOC and MPPT priority, the following 15 s included substantial export. The PV output at the event differed across runs because of earlier limit decisions.

| PV location | Regulation | Huawei at 90 s (kW) | Peak net export (kW) | Net export over 15 s (Wh) |
| --- | --- | ---: | ---: | ---: |
| AC-Out | Total | 9.663 | 6.663 | 19.44 |
| AC-Out | Per Phase | 7.326 | 4.326 | 12.17 |
| AC-In 2 | Total | 6.508 | 3.508 | 9.86 |
| AC-In 2 | Per Phase | 5.066 | 2.066 | 5.72 |

In the BMS runs at 14 kW PV and 9 kW load, battery charging fell from about 4.99 kW to zero at 5 s. Net export peaked at 5 kW. At 5%/s, export exceeded 1 W for 9–10 of the next 11 seconds. The 0.5%/s runs exported throughout the window. The first ESS request arrived a second earlier in the slower runs. These results describe grid-connected synthetic transients. They cannot establish safe island operation.

#### Smart Dongle emulator

Add `--modbus` to send the simulated service's commands through the [local Smart Dongle emulator](tools/simulate_smart_dongle.py). It pairs a TCP client and server on an ephemeral port on `127.0.0.1` and closes the listener before exchanging frames. It takes no host, port or GX settings. The only writable destination is the paired in-memory model. Each virtual second the test client reads power and limit with FC03 and sends any proposed watt command with FC16.

```bash
run_venus_test tools/simulate_dbus_power_limit.py --modbus --retained-limit \
  --device-ttl 90 --readback-delay 3 --ceiling-watts 11000
run_venus_test tools/simulate_dbus_power_limit.py --modbus --fault lost-ack
run_venus_test tools/simulate_dbus_power_limit.py --modbus --fault reboot --fault-second 8
run_venus_test tools/simulate_dbus_power_limit.py --modbus --device-ttl 90 \
  --retained-limit --fault refuse --fault-second 63
```

The following register behavior is specific to the emulator. Writes cover one whole register, most significant word first. The timing lab also accepts two exact FC03 blocks for [adaptive polling](docs/timed-ess.md#adaptive-block-reads).

| Address | Words | Model |
| --- | ---: | --- |
| 30015 | 10 | Read-only synthetic serial, checked on each guarded loopback poll |
| 30075 / 32080 | 2 each | Read-only rating and modeled output in watts |
| 40125 | 1 | Independent cap from 0 to 1,000 in tenths of a percent |
| 40126 | 2 | Watt limit with delayed readback, bounded by the configured ceiling and percentage cap |
| 42014 | 1 | Starts enabled. Disabling drops the temporary watt limit and rejects changes to both limits |
| 42017 | 2 | Raw 500 or 5,000 for 0.5%/s or 5%/s |
| 42019 | 2 | Timer in seconds, 0 retains the cap in this model |

`--fault` affects the first request second unless overridden. `lost-ack` discards a successful reply. `refuse` rejects the command without changing the cap. Both require a command on that tick. `disconnect` removes feedback for one tick. `reboot` replaces the simulated planner while retaining the recovery record and inverter state. Neither restarts a real service.

Compare `set_value_result` (D-Bus return code), `result` (simulated transport outcome), `limit_watts` (usable readback) and `power_watts` (output). `command_count` includes renewals and attempts without an acknowledgement. The diagnostics group also exposes `Transport`, `Result`, `CommandCount`, `DeadlineSecond`, `ConfirmedSecond` and `FallbackState`.

#### Smart Dongle latency and emergency priority

For repeated ESS requests, see the [timed controller experiment](docs/timed-ess.md). It couples the pinned Venus OS 3.90 controller to the private Smart Dongle and three Quattros. The experiment compares fixed and adaptive polling, then checks what happens when a write acknowledgement is lost. The installed driver and the scheduled timer trial are independent of this lab.

The lab defaults to `adaptive-blocks`. It groups adjacent reads and keeps a dedicated 40126 verification after every acknowledged command. Run `python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5` to compare requests, link occupancy and missed confirmations with single-register polling. Support for these blocks on physical hardware remains unverified.

The [recovery checks](docs/timed-ess.md#coincident-clouds-and-independent-observations) require independent site evidence and recheck the rating and gradient before resuming cuts. The [staircase experiment](docs/timed-ess.md#repeated-reductions) compares two possible responses to repeated reductions. Run `python3 -IS tools/compare_ess_polling.py --staircase --gradient 5` to see AC output alongside limit readback.

[simulate_dongle_latency.py](tools/simulate_dongle_latency.py) uses a virtual millisecond clock and synthetic Modbus frames. The default path stays in memory. An optional `--loopback` run creates a new private TCP pair on each reconnect and keeps the same simulated register bank. The delays and late callbacks are scheduled in the simulator. No address, GX settings, hardware or trial logs are used.

```bash
python3 -IS tools/simulate_dongle_latency.py --case fixed --trace
python3 -IS tools/simulate_dongle_latency.py --case slow-read --fifo --trace
python3 -IS tools/simulate_dongle_latency.py --case late-write --trace
python3 -IS tools/simulate_dongle_latency.py --compare 1000 --gradient 0.5 --seed 0
python3 -IS tools/simulate_dongle_latency.py --compare 1000 --gradient 5 --seed 0
run_venus_test tools/simulate_dongle_latency.py --case late-read --loopback --trace
run_venus_test tests/integration/check_smart_dongle.py
```

**Workload.** A previously identified 30 kW inverter produces 12 kW with a 30 kW limit. A burst of FC03 reads for power, rating, gradient and limit arrives at 50 ms intervals. A routine 9 kW request arrives at 200 ms and an emergency 0 W request at 250 ms. Both policies discard unsent ordinary commands at the trip and suppress later raises. Priority moves the emergency request ahead of queued telemetry. Neither policy interrupts an active exchange. Both reserve the next slot for register verification one second after a write acknowledgement. The separate `inflight` and `drop-write` cases start a normal command before telemetry.

**Timing assumptions.** A fixed exchange takes 200 ms. The seeded jitter experiment draws 80% of round trips from 50–350 ms, 15% from 351–2,000 ms and 5% from 2,001–10,000 ms, uniformly within each band. The same request type and occurrence get the same delay in each policy. Device processing occurs halfway through the round trip. The simulated output begins ramping after `--response-delay` seconds (default 2). The model retains the cap throughout the 120 s run. This distribution is synthetic and assumes no particular 42019 expiry on the physical device.

**Faults.** A read timeout (default `--timeout-ms 5000`) or lost link starts a new session after 2 s. Before sending a waiting cut, check the serial and obtain two matching limit readings. Reject replies from older connections even when transaction IDs repeat. An interrupted write or missing confirmation inhibits further commands in that run. The model never blindly repeats a write. A request still in transit when its session closes is modeled as undelivered. A previously accepted write can continue affecting AC power after the client has stopped waiting.

| Synthetic metric, seeds 0–999 | FIFO | Emergency priority |
| --- | ---: | ---: |
| Median queue wait | 1,251 ms | 153 ms |
| Median device acceptance | 1,519 ms | 324 ms |
| 95th percentile device acceptance | 9,413 ms | 4,984 ms |
| Confirmation within 3 s of the emergency | 433/1,000 | 748/1,000 |
| Median time to 0 W at 5%/s | 11.519 s | 10.324 s |
| Median time to 0 W at 0.5%/s | 83.519 s | 82.324 s |

Device acceptance was earlier in 954 pairs and equal in 46 at each ramp rate. Both policies confirmed 871 requests within the separate three-second window measured from FC16 dispatch. The other 129 runs comprised 108 confirmation timeouts and 21 ambiguous writes. `missed_3s` includes all unconfirmed runs and confirmations over three seconds from the trip. Percentiles include only observed events and report their sample counts.

Trace timestamps start at workload launch. Summary latencies start at the emergency. `accepted_ms`, `ramp_start_ms` and `zero_ms` use simulated device state. Only the acknowledgements and register replies reach the queue controller. `energy_10s_wh` integrates gross AC generation for ten seconds after the trip. Actual export, battery absorption, hardware latency and electrical protection remain unverified.

#### Compound Smart Dongle faults

The [fault simulator](tools/simulate_dongle_faults.py) runs 22 scenarios through the paired sockets with synthetic GX samples and ESS requests. Use the isolated `run_venus_test` function above. The optional guard is confined to this lab. It requires no GX service or installation settings.

```bash
run_venus_test tools/simulate_dongle_faults.py --scenario flapping --compare
run_venus_test tools/simulate_dongle_faults.py --scenario lost-renewal --gradient 5 --trace
for ttl in 10 30 60 90 120; do
  run_venus_test tools/simulate_dongle_faults.py --device-ttl "$ttl" --compare > "dongle-$ttl.json"
done
```

Each 210 s run starts at 12 kW available on a 30 kW model. ESS proposes 9 kW every 5 s starting at second 1. Both 0.5%/s and 5%/s run by default. The default 90 s timer assumes expiry even under continuous polling. This is a hypothesis about 42019. `--compare` adds the original source policy to each experiment.

| Event | Guarded model with 90 s timer |
| --- | --- |
| Initial acknowledgement lost, including a subsequent outage | Confirm the changed 40126 by reading it. No immediate resend. |
| Acknowledgement lost on renewal | Stop at `unknown-renewal`. An unchanged limit cannot confirm a new expiry. |
| Refused write or readback later than the 3 s window | Stop even if the new value eventually appears. |
| Confirmed cap, output stuck above it | Stop at `ac-stalled` after 12 further qualifying samples without a drop greater than 10 W. A 10 s delay followed by normal ramping passes. |
| External change, including during an outage | Leave the other limit alone. An identical external value cannot be detected this way. |
| Partial read or dongle restart | Discard incomplete telemetry. Require two consistent reads and retain the original command time. |
| Inverter restart | Model zero output during the restart. Compare retained and cleared limits. An unexpected reset blocks control. |
| 36 two-second outages in 180 s | 37 attempts become 7 over the full run, including 6 renewals. The cap stays at 9 kW. With stalled AC the guard stops after one attempt. |
| Stale GX or generator transfer during an outage | Request zero when communication and ownership permit. After stale GX data, require three fresh grid proposals before raising the cap. |

`--trace` samples before each command. `ac_w` and `readback_w` come from FC03. `device_ac_w` and `device_w` are hidden fixture values for verification only. `attempts` includes rejected writes and `renewals` counts same-value attempts. `accepted` counts accepted FC16 watt writes, including those with a discarded reply. A restart models timed unavailability on the existing socket pair.

Blocking stops new commands for the run. It cannot hold a cap after device expiry or guarantee that AC power falls. In `timer-offline` the 90 s cap expires at second 91 while feedback is unavailable. The model sees the ceiling at second 94 and reapplies the cap at second 95. With shorter timers the recovery record is too old and the model stays blocked.

#### Rehearse a cold restart with a disk journal

```bash
python3 -IS tools/simulate_ess_restart.py
# Keep synthetic transactions in a new directory for inspection.
python3 -IS tools/simulate_ess_restart.py --directory "$(mktemp -d)/journal"
```

The [restart experiment](tools/simulate_ess_restart.py) uses a simulated 30 kW inverter. Each transaction has a new private file. It flushes the planned limit and directory before dispatch, then appends the acknowledgement and matching register readback as separate durable records. Chained checksums detect corruption and ordering errors. They cannot authenticate a writer or detect replacement with an intact older file.

A separate process reads the files after the writer exits. The model compares device identity, boot ID, synchronized UTC, uptime and the original ESS and timer deadlines. It requires two consecutive agreeing readings and grid evidence. A pending dispatch stays ambiguous even when the readback matches. A changed cap can belong to another controller. A confirmed match only permits fresh evaluation (`requalify`). No branch restores 100%, renews an old command or authorizes control. An identical external command cannot be distinguished from the original. This exercises process loss with modeled reboot clocks. It cannot establish filesystem durability during physical power loss.

### Power loss and site faults

```bash
python3 -I -S tools/simulate_power_faults.py --device-ttl 90 --sweep
python3 -I -S tools/simulate_power_faults.py --retained-limit --cutoff 20 --gradient 5
```

One synthetic 9 kW request at second zero limits a 30 kW inverter. `--cutoff` is the last online second. Complete Cerbo power loss stops both the planner and watchdog. An Ethernet outage leaves the controller running and reconnects at second 75. A simulated inverter reboot loses five seconds of feedback and clears the limit unless retention is selected. The report separates the hidden model's return time from the first observed confirmation. No network clients or hardware are used.

`--sweep` checks all 60 cutoff points for five timer settings and two expiry assumptions. With ideal automatic expiry, timers of 10, 30 and 60 seconds met the 60-second deadline in 60/60 cases each. Timers of 90 and 120 seconds met it in 3/60 each. With a retained limit, only the three cutoffs after the explicit release at second 57 succeeded for each timer. These are deterministic cases, not failure probabilities or measured Huawei behavior.

Separate AC-Out scenarios cover BMS loss, a zero charge allowance, a balanced 6 kW heat pump stopping at 14 kW PV and transfer to a generator. The pump case assumes a full battery and 8 kW remaining demand. The AC-only response model assumes a two-second delay and the selected ramp. Reverse power and unabsorbed energy describe exposure in the model. No physical protection or frequency response is assumed.

### Combined AC coupling emergencies

[simulate_ac_emergency.py](tools/simulate_ac_emergency.py) runs entirely in memory. It combines the driver's diagnostic `VictronShadow` proposals, the offline ESS supervisor and watchdog, the simulated inverter and the three-Quattro power balance. It uses no real ESS controller, network, D-Bus, Modbus client or hardware configuration.

```bash
python3 -IS tools/simulate_ac_emergency.py --sweep
python3 -IS tools/simulate_ac_emergency.py --source grid --fault meter-stale --fault-at 4 --restore-s 20
python3 -IS tools/simulate_ac_emergency.py --fault cerbo --fault-at 16 --gradient 5 --device-ttl 10
python3 -IS tools/simulate_ac_emergency.py --fault cerbo --fault-at 16 --gradient 5 --device-ttl 10 --retained-limit
python3 -IS tools/simulate_ac_emergency.py --fault dongle --fault-at 16 --restore-s 25 --gradient 5 --trace
python3 -IS tools/simulate_ac_emergency.py --source generator --generator-s 5 --gradient 5
python3 -IS tools/simulate_ac_emergency.py --fault cerbo-bms --derating initial --trip-delay-s 0.1
```

At 0 s the load changes to 1 / 1 / 1 kW and the grid opens by default. The 30 kW inverter starts with 14 kW available and a 14 kW limit last renewed at −1 s. Set `--initial-limit-w` below `--pv-w` to start curtailed. The defaults include 100% SOC, zero charge permission, 320 A discharge allowance, 51 V DC and zero MPPT. Adjust `--loads-w`, `--soc-pct`, `--ccl-a`, `--dcl-a`, `--mppt-w` and `--priority` for other cases.

- `--source grid` keeps the grid connected. `island` removes it. `generator` starts with an island and connects a generator at 5 s by default. Position 1 keeps Huawei on AC-Out. Position 2 separates upstream PV when the grid opens. Grid and generator intervals assume pass-through. In an island each phase targets zero external flow with the existing converter limits and 95% conversion efficiency. Positive residuals are unmet demand and negative residuals are unabsorbed generation. Both can occur together.
- `--fault` selects `none`, `cerbo`, `dongle`, `meter`, `meter-stale` (grid only), `bms` or `cerbo-bms`. `--restore-s` ends the fault at an absolute second. Cerbo loss stops the watchdog too. Dongle loss hides readback. A frozen meter pair ages without renewing ESS demand. AC-Out island estimates use local output measurements. Missing BMS data disables modeled conversion, battery exchange and MPPT. Actual equipment behavior during an outage remains unknown.
- The model polls every second. Ordinary proposals can tighten a limit, with no grid feedback supplied to authorize increases. Timer expiry, watchdog release and journal recovery are independent paths back to 30 kW. The default assumes a 90 s device timer. `--retained-limit` disables automatic expiry. Neither assumption establishes Huawei register behavior.
- Frequency response is off by default. `--derating initial` or `rated` uses the illustrative sweep described below. Only `--trip-delay-s` adds a latched trip. Transfer to a generator cancels an unfinished sweep and removes its cap. A completed trip stays latched. The prescribed frequency is independent of the power imbalance.

`--sweep` covers 19 combinations at the default duration. `--trace` includes intervals of at most 100 ms. Power values are midpoint estimates, SOC is the value at interval end and commands occur at the left boundary. Readback is only available on poll ticks. The hidden device limit can change without any observed confirmation. Generator reverse power sums individual reverse flows even during net import.

| 120 s AC-Out island example | Unabsorbed time | Unabsorbed energy |
| --- | ---: | ---: |
| Control available, 0.5%/s | 76.33 s | 121.20 Wh |
| Control available, 5%/s | 10.33 s | 20.37 Wh |
| Cerbo lost at 16 s, 5%/s, 10 s expiry | 109.33 s | 311.67 Wh |
| Same outage, retained limit | 10.33 s | 20.37 Wh |
| Cerbo and BMS lost at 0 s, no frequency response | 120 s | 366.67 Wh |

In the 10 s expiry example the last renewal at 11 s expires at 21 s. The surplus returns and reaches 11 kW. A different test with a 90 s timer and Cerbo restored at 25 s exposes a recovery release at 26 s before a fresh cut at 29 s. These are modeled failure paths. The simulation cannot establish protection settings, island stability or safe generator operation.

#### Source-specific emergency recovery (offline only)

The examples above use `--policy legacy`. Select `--policy source` to compare the [alternative recovery policy](tools/ess_source_recovery.py) on the same plant. This switch exists only in the simulator.

```bash
python3 -IS tools/simulate_ac_emergency.py --policy source --sweep --fault-at 16 --restore-s 25 --gradient 5
python3 -IS tools/simulate_ac_emergency.py --policy source --source grid --fault meter-stale --fault-at 16
python3 -IS tools/simulate_ac_emergency.py --policy source --fault bms --fault-at 16 --gradient 5
python3 -IS tools/simulate_ac_emergency.py --policy source --source generator --grid-return-s 32 --gradient 5 --trace
```

| Supply seen by the simulated GX | Decision while communication is available |
| --- | --- |
| Established grid | Keep normal ESS timing. With no fresh demand the planner requests the ceiling 57 s after the last accepted demand, reserving 3 s to confirm it. A missing meter alone does not imply an island. |
| Island on AC-Out | Renew the existing bound or tighten it to the local proposal. Hold through initial sample matching. Missing BMS or invalid island data requests zero. A tighter bound, including zero, stays latched until grid handoff. |
| Generator or unknown source | Request zero and renew it. A positive proposal cannot override this decision. |

The pre-event grid is assumed known. After a link gap, two consecutive matching readbacks must pass the intent, device, age and timer checks. An unexpected limit or expired journal blocks further commands and reports `ownership-conflict`. A modeled timer expiry can expose the ceiling during the outage. The controller can reapply a valid protective bound only after communication returns.

`--grid-return-s` reconnects the grid at an absolute second after islanding or generator transfer. After a source change or communication gap, three consecutive fresh grid proposals and confirmation of the prior command are required to lift the bound. The first handoff uses the lowest of the three proposals. Missing data restarts the count. This sample count is an experimental assumption. Normal placement-based rises still lack feedback in this study.

| 120 s AC-Out example at 5%/s, 90 s timer | Legacy | Source-specific |
| --- | --- | --- |
| Island, Cerbo offline from 16 to 25 s | 30 kW at 26 s, surplus returns at 28 s | 3 kW at 26 s, no second surplus |
| Island, BMS lost at 16 s | 149.72 Wh unabsorbed, 0 Wh unmet | 20.37 Wh unabsorbed, 84.17 Wh unmet |
| Generator at 5 s, grid returns at 32 s | Zero remains held | 3 kW at 35 s after fresh grid proposals |

The generator still sees an initial 8 kW reverse peak in the last example. A zero request takes time to affect AC power. At 0.5%/s with BMS lost from 16 to 25 s, the new zero request restarts the assumed two-second response delay. Unabsorbed energy increases from 121.20 to 126.23 Wh. The model disables battery exchange during BMS loss. These trade-offs depend on the simulated plant. Neither policy controls device expiry during an outage or establishes physical protection.

#### Source transfers with the stock controller

[check_venus_recovery.py](tests/integration/check_venus_recovery.py) uses the same pinned beta22 lab as the controller check above. With the verified local root and isolated Docker options from `run_pv_controller`, replace the script name with `tests/integration/check_venus_recovery.py`. Run once with `--mode 1` and once with `--mode 2`.

The 60 s test verifies the sender PID of real hub4control calls on private D-Bus. It injects synthetic AC-Out telemetry, with grid on input 2, islanding at 12 s, a simulated controller interruption at 15 s, loss of BMS at 18 s, generator at 20 s, contradictory inputs at 27 s and grid return at 30 s. The interruption exercises loss of state and readback in the model. The Victron executable stays running. The fixture checks command arbitration and readback, without simulating electrical stability or opening a Modbus connection.

Only the opt-in laboratory service uses this interface. A stale or inconsistent snapshot or missing BMS requests zero. Grid calls cannot override local island demand or a generator cut. After transfer, three fresh proposals are required, each capped by synchronized phase measurements. Actual requests can arrive five seconds apart, so this lab and daily replay allow up to six seconds between proposals while valid grid evidence continues. The one-second emergency sweep still requires consecutive proposals.

##### Stock controller through the Smart Dongle

For the end-to-end variant, use the same verified local files and Docker isolation as above. In the definition of `run_pv_controller`, replace `check_venus_controller.py` with `check_venus_recovery.py`, then run both modes.

```bash
run_pv_controller --mode 1 --modbus
run_pv_controller --mode 2 --modbus
```

The stock beta22 controller sends PV and phase requests on private D-Bus. The lab checks sender PIDs, runs three simulated Quattros on grid, and routes the PV service's watt commands through paired FC16/FC03 sockets. Grid phase targets are discarded during source transfers. The island and generator use synthetic source and load inputs. This checks arbitration, not electrical stability. The fixture assumes 5%/s, a 2 s AC delay and a retained cap. The timer experiment below runs separately.

At second 12 the reply to the 3 kW island cut is lost. Readback at 13 must confirm the cap without another write, while AC is still higher. The dongle restarts at 15. BMS loss at 18 calls for zero through generator operation. The grid returns at second 30. After three new grid proposals the handoff uses the tightest bounded proposal. By default, stale L2 data at 55 calls for zero. A second restart at 57 followed by a different serial at 58 blocks further writes.

##### Battery discharge after grid return

Compare the same 90 seconds after grid return in each mode. The three final faults move to seconds 120, 122 and 123. Use the recovery version of the helper above.

```bash
for mode in 1 2; do
  run_pv_controller --mode "$mode" --modbus --recovery-seconds 90 --meter-only > "meter-$mode.json"
  run_pv_controller --mode "$mode" --modbus --recovery-seconds 90 > "output-$mode.json"
done
```

The meter sees residual demand after the Quattros supply part of the load. The old limit (`grid_cap_w`) added only that residual to current PV, less the import setpoint. The new AC-Out calculation (`recovery_cap_w`) checks how much measured converter output PV can replace. It uses the sum in Total and three times the least-loaded phase in Per Phase. It excludes conversion losses and checks candidate grid flow against the same VE.Bus targets and DC limits. The ESS request and independent load cap remain upper bounds.

Extra allowance requires coherent grid, battery and VE.Bus measurements on AC-Out with grid on input 2, active phase control and net battery discharge. When DC solar or charging is present, the preview must also match measured MPPT use and the BMS allowance. Without that evidence the additional allowance is zero. Invalid source or meter data still invokes source protection. After handoff, fresh feedback also reaches the adaptive rise filter. The experiment assumes constant loads and phase targets during each preview and does not change the installed driver.

Compare `recovery` (seconds 30–119) and `last_minute` (60–119). Both integrate one-second samples and report discharge, PV, import and export in Wh. Net export can be zero while a phase exports in Total. Controller calls can arrive on different ticks across runs. The paired tests in `tests/test_grid_return.py` use identical request times, phase targets and loads for both policies.

##### Repeated transfers, changing loads and DC solar

Run the [synthetic comparison](tools/simulate_grid_return.py) locally. Its 24 cases use identical 14 kW proposals every five seconds and 225 W per phase as synthetic input targets. The model covers Total and Per Phase, 0.5 and 5%/s ramps, initial SOC of 85 and 100%, and three charging priorities. It uses the existing 76.8 kWh nominal bank (16 × 4.8 kWh), a 20% model floor, three Quattros, a 51 V DC approximation, a 320 A discharge ceiling and a two-second Huawei delay. These are simulation inputs only.

```bash
python3 -IS tools/simulate_grid_return.py > comparison.json
python3 -IS tools/simulate_grid_return.py --trace > traces.json
python3 -IS tools/simulate_grid_return.py --full-shed > matched-step.json
```

For actual controller calls, use the isolated `run_pv_controller` helper above with the script name changed to [check_dynamic_return.py](tests/integration/check_dynamic_return.py). This runs the pinned beta22 controller with paired loopback Modbus sockets. Choose `--priority mppt`, `ac` or `adaptive` and `--soc 85` or `100`. The adaptive policy defaults to MPPT priority. When measured AC and available DC generation together exceed load plus charge capacity, it lets DC solar yield during the AC ramp while still reserving the MPPT share of the next charge budget. The fixed AC policy gives rectified Huawei power first use of that budget. The model never sends an MPPT command to a device.

```bash
for mode in 1 2; do
  for rate in 0.5 5; do
    run_pv_controller --mode "$mode" --gradient "$rate" --priority adaptive --soc 85
  done
done
```

The 190 one-second samples include generator transfer at 5 s, grid at 10 s, island at 20 s, grid at 24 s and another island at 28 s. The grid returns at 32 s with a modeled 6 kW pump running. Available PV rises from 2 to 14 kW at 44 s. The pump stops at 50 s, load returns to 12 kW at 70 s and drops to 1 kW at 105 s with charging prohibited. At 120 s, 4 kW of MPPT and a 200 A charge allowance become available. The next transfer at 125–129 s precedes a mixed-source recovery. The allowance drops to 40 A at 160 s and zero at 167 s. BMS communications fail at 180–182 s.

- Energy and export metrics cover only the 172 physical grid samples, including transient flow during invalid control data. Commands cover the entire run. Each event ends at the next event. Island and generator intervals exercise arbitration only. Grid targets are cleared and the model requests zero there. This fixture does not solve island frequency or generator backfeed.
- Compare PV power at the start of each event. A faster ramp can reach a higher initial output and thus a higher peak when load drops. For equal starting conditions, `--full-shed` uses a separate 90 s grid test with 12 kW of AC generation, pass-through converters, 100% SOC and 4 kW of available MPPT. The 12 to 1 kW load step triggers an immediate cap even between ESS calls. This test keeps the battery full, unlike a long run starting at 100% SOC.
- Every transfer revokes previous proposals. A grid handoff needs three fresh ones. Extra discharge allowance ends after five consecutive confirmed, settled samples without discharge or 180 s on a continuous return. A new interruption restarts qualification. A tighter load or DC budget can trigger a cut before the next proposal.
- The AC-Out lab compares fresh VE.Bus input against each meter phase with 50 W tolerance. Balanced phase errors can cancel in the total. Matching stale values on both sources cannot be detected this way. Invalid evidence revokes pending proposals. A confirmed rise with verified feedback, sufficient simulated sun and no progress above 10 W for 12 s rolls back to the preceding limit or a stricter pending request. This diagnostic depends on available sunlight known to the simulator.

##### Six-second Huawei power forecast (offline experiment)

The [forecast](tools/ess_forecast.py) estimates AC output after a proposed limit increase during grid recovery on AC-Out. It is off by default and only exists in the checked simulation. The first handoff, tighter requests, source protection and command lease still use the existing logic.

```bash
python3 -IS tools/compare_power_forecast.py --trace > pairs.json
python3 -IS tools/simulate_grid_return.py --forecast --trace > mixed.json
```

The [paired comparison](tools/compare_power_forecast.py) repeats 24 scenarios with the usual 600 W step ceiling and the experimental policy. Each 90 s grid window follows a generator interval. Load starts at 2, 3 and 4 kW on the three phases. Half the trials drop to 1 kW total after 35 s. Both runs receive the same 5.4 kW proposals for handoff, then 9 kW proposals every five seconds. Targets stay at 225 W per phase with zero charge allowance. The plant varies ramp rate (0.5 or 5%/s) and response delay (1, 2 or 4 s) independently of the estimator.

For the isolated beta22 controller, use the recovery helper above with `check_venus_recovery.py` and `--mode 1 --modbus --recovery-seconds 90 --forecast`. Repeat with `--mode 2`. The mixed-source helper with `check_dynamic_return.py` also accepts `--forecast`. Omit the flag for a baseline. Controller request timing can vary between runs.

- Only acknowledged, settled rises with readback and at least two interior slope samples qualify. Estimates expire 60 s after the measured command. A gap, changed solar or DC budget, failed command, tighter limit or conflicting response invalidates the estimate. The lab knows currently available PV. It never reads future samples to select a command.
- A fresh request and three settled observations are required. A normal 600 W rise must fit within a five-second interval including the larger of the measured AC and readback delays. Otherwise the original rise filter applies. The forecast can authorize up to 3 kW on this 30 kW model. It checks the request, recovery cap, available PV, measured discharge, charge room after MPPT and projected grid flow each second. A drop above 50 W/s on any phase pauses a qualified rise. Smaller declines are extrapolated over six seconds.
- `recovery_s` counts seconds from grid return until discharge stays within 1 W of zero or the battery charges, with at least five final samples. It is null for an incomplete recovery or the paired load rejection. `prediction` scores AC output up to a gap or superseding command. Missing forecasts yield null errors. Zero error on a deterministic ramp says nothing about unexpected load changes.

**Load rejection remains a limitation.** At 5%/s and 2 s delay, the paired Total case recovers in 25 s instead of 69 s under constant load. With the abrupt 9 to 1 kW drop, peak net export rises from 5 to 7.4 kW and exported energy from 5.83 to 10.22 Wh. Both policies issue the cut on the first changed sample. More PV is already flowing before that sample. This experiment provides no zero-export guarantee.

##### Adaptive reserve and response history (offline only)

These optional AC-Out experiments leave the driver, ESS setpoint, device timer and Shadow Mode untouched. The [reserve](tools/ess_adaptive.py) limits the modeled PV proposal. Quattros may supply part of the difference from the battery. A reserve of 1 kW does not guarantee 1 kW of measured import.

```bash
python3 -IS tools/compare_power_forecast.py --adaptive --trace > four-policies.json
python3 -IS tools/simulate_grid_return.py --adaptive --trace > adaptive-mixed.json
python3 -IS tools/stress_grid_return.py --cases 10000 --seed 390000 --workers 8 --save stress-results
python3 -IS tools/stress_grid_return.py --seed 391890 --trace > replay.json
```

The first comparison and [stress sweep](tools/stress_grid_return.py) distinguish four policies. `baseline` retains the 600 W rise filter. `forecast` uses the original forecast. `reserve` adds headroom to the baseline. `adaptive` combines headroom and history-aware forecasting. For the mixed profile, `--adaptive` selects the combined policy, independently of MPPT priority. The same switch works in the isolated `check_dynamic_return.py` controller helper above.

- The reserve starts at 50 W and increases with load above 5 kW, the six-sample load range, limited charging room and measured latency. It is capped at 2 kW for the 50 W fixture. Only observed battery charging after subtracting MPPT can add room, within the remaining DC allowance. The reserve can prolong battery discharge even at constant load.
- `response.up` and `response.down` summarize up to 16 settled steps over 120 s. Only confirmed steps with two interior slope samples qualify for a rate. Each direction uses its slowest observed rate and longest delay. A change above 10% in rate or one second in delay requires requalification. Gaps, missing evidence, changed sun, lost acknowledgements and rejected commands clear history. The original six-second forecast still requires a fresh rise. Until three consistent rises and one measured fall, its step is at most 1.5 kW. A measured fall can tighten it further. The trace records `reason`, `reserve_w` and the confidence of each direction. Confidence labels describe evidence counts, not statistical probabilities.
- Each seed fixes 75 one-second samples for all four policies, including a 3–7.5 kW pump, variable sunlight, MPPT, SOC, charge cuts, independent up/down rates, AC lag and readback jitter. A fault can coincide with the pump stop or a request. Faults include stale meter or phase timestamps, BMS loss, offline transport, a GX restart retaining only the journal, island and generator transfers. Non-grid intervals test arbitration only. Energy and peak export use physical grid seconds even if telemetry is unavailable. Commands count all intervals.
- Use a new directory for `--save`. It contains the summary and reproducible traces for worst peaks, energy, regressions and command violations. The sweep exits nonzero for a failed command invariant. Check export, import, PV, discharge and command counts separately. A valid command can still leave transient export while the plant responds. Compare forecast errors alongside sample counts because the two predictors can qualify different steps.

For seeds 390000–399999, mean energies per case and the 95th percentile of peak net export were:

| Policy | Huawei Wh | Import Wh | Export Wh | Discharge Wh | P95 peak W |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 27.43 | 13.92 | 0.294 | 56.53 | 1,150 |
| Forecast | 28.42 | 13.85 | 0.451 | 55.91 | 2,100 |
| Reserve | 25.93 | 14.51 | 0.247 | 57.07 | 819 |
| Adaptive | 26.49 | 14.47 | 0.312 | 56.69 | 1,450 |

All four policies passed the command checks. Both reserve variants still reached 6.58 kW of net export with a stale phase in seed 392641. The combined policy increased peak export over baseline in 461 cases and reduced it in 411. These short synthetic windows emphasize disturbances and cannot estimate daily savings or establish safe equipment limits.

##### Telemetry and timer experiments

Use the earlier `run_venus_test` helper with the cached image and loopback only.

```bash
run_venus_test tools/simulate_telemetry_faults.py
run_venus_test tools/simulate_telemetry_faults.py --balance
run_venus_test tools/simulate_dongle_timers.py --device-ttl 90
run_venus_test tools/simulate_dongle_timers.py
run_venus_test tests/integration/check_dongle_evidence.py
```

The [telemetry matrix](tools/simulate_telemetry_faults.py) covers 11 cases at both ramp rates. The opt-in lab requires matching one-second timestamps for the BMS and, on grid, the meter and each phase. It compares phase sums against total power and a synthetic Victron PV estimate against FC03, with 50 W tolerance. An unchanged value with a fresh timestamp is allowed. Data frozen behind a falsely updated timestamp can escape detection. Invalid site data requests zero only when the device is identified and the recovery policy permits a command. Three new grid calls are required before raising the cap. A 3 kW charge budget falling to zero cuts the 9 kW request to the 6 kW load, preserving stricter requests. Two consecutive rises over 10 W above a confirmed cap block the run, as does a serial mismatch. These thresholds and synthetic measurements are for testing only.

The optional `--balance` matrix adds 48 loopback cases across Total and Per Phase, AC-Out and AC-In 2, and both ramp rates. With `check_balance=True`, the [guard](tools/ess_telemetry.py) checks individual meter phases and net power against VE.Bus inputs. For AC-In 2 it subtracts one third of Huawei generation from each input. It estimates battery charging from both MPPTs and the three input/output differences, applying 95% efficiency separately in each direction. The fixture assumes balanced Huawei generation, no other upstream loads, no other DC consumers and synchronized one-second observations. Its 50 W tolerance is a simulation parameter.

Five faults cover a frozen meter with fresh timestamps, swapped phases, one stale MPPT, battery drift and a shared VE.Bus/meter bias. On disagreement the model drops queued increases and invokes the existing unknown-source policy. Raising a confirmed protected limit requires three new grid proposals. In this fixture the 7 kW load plus 4 kW charge budget minus 2.4 kW of DC solar permits 8.6 kW. Constant, consistent readings remain valid. Correlated faults that preserve all balances can escape detection. The installed driver is unchanged.

The [timer matrix](tools/simulate_dongle_timers.py) uses a single accepted 9 kW command at second 0 by default. It compares five timer settings under continuous polling, an open but silent connection, Cerbo loss, Ethernet loss, a dongle restart and a two-second outage. Interruptions start at 7 s after the last read at 6 s. A restart here interrupts communication, leaving the inverter running. Each scenario ends at the configured timer plus 12 s.

| Assumed 42019 behavior at 90 s | Continuous reads | Open, silent | Sustained link loss |
| --- | ---: | ---: | ---: |
| From last watt command | 90 s | 90 s | 90 s |
| Reset on any successful FC03 | Held | 96 s | 96 s |
| Start on disconnect, cancel on reconnect | Held | Held | 97 s |
| Retain regardless of timer | Held | Held | Held |

`expires_s` records the hidden device transition. `observed_s` records the first successful read of the ceiling. A missing observation cannot establish retention. Continuous polling alone cannot distinguish the last three hypotheses if the limit stays in place. None of these runs identifies the behavior of a physical inverter.

#### Compare device timer hypotheses

```bash
python3 -IS tools/compare_ess_timers.py --gradient 5 --cut 16
python3 -IS tools/compare_ess_timers.py --gradient 0.5 --cut 16
python3 -IS tools/simulate_ac_emergency.py --policy source --device-ttl 0 --fault cerbo --fault-at 16
```

Each comparison runs 121 synthetic 180 s cases. The model tests 10, 30, 60, 90 and 120 s with automatic expiry and with retention despite scheduled renewals. The separate zero setting models a persistent command without renewals. The normal grid ESS timeout still applies while connected. The zero option is confined to simulation and cannot be selected for a daylight trial.

Each supply includes continuous control, Cerbo loss at the selected second and a 15 s link outage. The grid adds a frozen meter. The island adds a pre-existing 1.5 kW cap. At 14 kW available PV and 1 kW demand per phase the unrestricted reference requires zero battery discharge. Commands exclude the pre-event setup. The report distinguishes hidden expiry, observed readback, grid export, unabsorbed power, generator backfeed and additional battery discharge.

`eligible_by_behavior` orders timers by command count within each hypothesis. `screened` requires no modeled deadline miss, off-grid expiry or release, or ownership conflict under every applicable hypothesis. This screen does not guarantee adequate power balance. With Cerbo lost at 16 s, no timer met the grid deadline across both expiry assumptions. A persistent command avoided off-grid expiry but sustained the tight cap, drawing 78.95 Wh from the battery in 180 s. No result changes a hardware setting.

### AC-coupled load rejection on AC-Out-1

The [offline power-balance model](tools/simulate_ac_coupling.py) starts with a balanced load matching PV generation. At second zero the load drops to the selected values. The default case has no grid, generator, remote control or assumed frequency protection. It uses a 30 kW three-phase PV inverter producing 14 kW, one Quattro 48/10000/140 per phase, a full nominal 48 V 1,600 Ah battery, zero charge permission and zero MPPT power.

```bash
python3 -I -S tools/simulate_ac_coupling.py
python3 -I -S tools/simulate_ac_coupling.py --pv-w 12400 --loads-w 800 100 100
python3 -I -S tools/simulate_ac_coupling.py --mode remote --gradient 5 --delay-s 2 --release-s 90
python3 -I -S tools/simulate_ac_coupling.py --mode frequency --rise-s 1.5 --derating initial --trip-delay-s 0.1 --csv
python3 -I -S tools/simulate_ac_coupling.py --soc-pct 85 --bms-a 100 --vebus-a 24 --dc-v 50 --mppt-w 2000
python3 -I -S tools/simulate_ac_coupling.py --mode generator --load-w 1000
```

| Illustrative response to 14 kW → 0 load | Time with surplus in 120 s | Unabsorbed energy |
| --- | ---: | ---: |
| No control or trip | 120 s, still present | 466.67 Wh |
| Sustained remote cap, 2 s delay, 0.5%/s | 95.33 s | 189.26 Wh |
| Sustained remote cap, 2 s delay, 5%/s | 11.33 s | 25.93 Wh |
| No derating, assumed 1.5 s rise to threshold plus 0.1 s to trip | 1.60 s | 6.22 Wh |

- `island` models loss of control with no confirmed response. `remote` assumes a sustained cap at the remaining total load and linear change as a percentage of **rated** watts per second. Optional `--release-s` starts a return to available PV at the same slope. The delay, slope and release are assumptions.
- `frequency` prescribes a linear sweep from 50 to 51.50 Hz. The default has no derating or trip. `--derating initial` models a linear fall from 50.20 Hz to 48% of pre-event PV. `rated` tests an alternative 48% of nameplate ceiling, above the entire study range. Only `--trip-delay-s` adds disconnection after reaching 51.50 Hz. This is independent of the remote gradient.
- `grid` and `generator` assume a stiff AC input without AC charging. Positive `ac_input_w` means net import. `backfeed_w` sums reverse flow on individual phases. A generator backfeed warning indicates a conflict even when total import is positive. The model gives no assurance that the input can accept reverse power.

JSON includes the scenario, peaks, integrated energy and event points. CSV contains only the points. Interpolate linearly between distinct timestamps. Repeated times preserve both sides of an instantaneous change. Positive `l1_w`, `l2_w` and `l3_w` indicate phase surplus. The island model assumes unity power factor and lossless transfer via the common DC bus. It caps each phase at the [Quattro](https://www.victronenergy.com/upload/documents/Brochure-Self-Consumption-%26-Energy-Storage_EN_WEB_2026-02.pdf#page=47) 8 kW continuous inverter reference at 25 °C and 140 A charging reference. Demand above the continuous reference is reported separately. Constant MPPT power shares the BMS limit with net VE.Bus charging. Initial empty capacity bounds accepted charge. Discharge demand earns no new charge permission.

**Unabsorbed energy measures the gap between generation and modeled sinks.** It does not predict battery current, voltage excursions, the survival time of the island or the operation of protection. Frequency response and trip timing need independent verification. See [Victron's load-loss example](https://www.victronenergy.com/live/ac_coupling%3Astart) and [ESS design limits](https://www.victronenergy.com/media/pg/Energy_Storage_System/en/system-design.html).

### One day on AC-Out with Total and Per Phase

[simulate_home_day.py](tools/simulate_home_day.py) runs the same synthetic 24 hours twice in one-second steps. It uses the offline ESS planner and inverter model in memory. It makes no network, D-Bus or Modbus calls.

```bash
python3 -I -S tools/simulate_home_day.py
python3 -I -S tools/simulate_home_day.py --csv --interval 60 > /tmp/home-day.csv
python3 -I -S tools/simulate_home_day.py --peak-w 12400 --mppt-peak-w 4000
python3 -I -S tools/simulate_home_day.py --gradient 5 --device-ttl 90
python3 -I -S tools/simulate_home_day.py --no-outage
python3 -I -S tools/simulate_home_day.py --island-pv
```

The house consumes 58.72 kWh including 17.75 kWh for a three-phase heat pump. Single-phase loads vary throughout the day. A balanced 9 kW load switches off at 12:35:02. Available Huawei power peaks at 14 kW with two cloud events. By default the grid and Huawei drop out from 13:15 to 13:45. The battery supplies the house during this interval. MPPT input defaults to zero.

- **Total** targets 50 W of combined import. The three Quattros share the correction equally. **Per Phase** targets one third of 50 W on each phase and allows energy transfer through the DC bus. Both send one total PV request every five seconds while online with sunlight. The starting point is either the sum of loads or three times the smallest load. The model adds AC-equivalent charging headroom after MPPT and subtracts the grid target. These are approximations based on [Victron's multiphase regulation](https://www.victronenergy.com/media/pg/Energy_Storage_System/en/multiphase-regulation.html) and [Venus OS 3.90 beta notes](https://community.victronenergy.com/t/venus-os-v3-90-beta19-available-for-public-testing/63281).
- The 76.8 kWh battery starts at 87% with an 80% reserve even during islanding. Assumptions include 15.36 kW net DC limits in both directions and 95% efficiency per conversion. After reaching 100%, charging resumes at `--recharge-soc` (99% by default) or the reserve, whichever is higher. The 30 kW inverter ramps at 0.5% of rating per second with one-second readback, a 30-second hold on increases and a simulated 10-second timer.

| Default day | Total | Per Phase |
| --- | ---: | ---: |
| Huawei generated / available, kWh | 42.49 / 79.61 | 42.41 / 79.61 |
| Grid import / export after summing phases, kWh | 13.17 / 0.31 | 13.81 / 0.47 |
| Net import for the day, kWh | 12.87 | 13.34 |
| Exports summed without phase cancellation, kWh | 9.76 | 0.47 |
| Conversion losses, kWh | 2.01 | 2.40 |
| Final SOC | 80% | 80% |
| Simulated commands including renewals | 8,247 | 8,247 |

Grid import and export split the **sum** of signed phase powers every second. Phase export instead adds all outgoing flows, including battery power while other phases import. These are alternative views of the same flows. Neither establishes utility billing. The lower net import in Total reverses with `--no-outage`. Results depend on the load profile and charging assumptions.

Default JSON includes separate PV shortfalls during disconnection and while online (including ramp delays), peak export and the first 120 seconds after the load drop. CSV reports interval means in W, positive grid values for import, final SOC, counts and the last request, command and readback in each interval. Choose 1, 60, 300 or 900 seconds. Directions are split before averaging.

With `--island-pv`, the model stops issuing commands but leaves Huawei producing as its modeled limit expires. Excess and unmet energy are reported separately with zero grid flow. This stress case omits frequency response, voltage, protection and generator operation. It cannot establish whether an island remains stable or how production firmware will behave.

### Home model with extended Shadow Mode import

To fit the Quattro model from observed AC and DC flows and check its errors on later segments, see [Calibrate the house model](docs/offline-checks.md#calibrate-the-house-model).

[house_twin.py](tools/house_twin.py) compares four policies in both Total and Per Phase. Each of the eight runs has its own battery state, inverter, limit and response history. The tool runs in memory with a local file or a synthetic day. It never connects to D-Bus, Modbus or a live recorder.

```bash
python3 -I -S tools/house_twin.py --synthetic > home.json
python3 -I -S tools/house_twin.py --synthetic --gradient 5 --delay 2 > fast.json
python3 -I -S tools/house_twin.py shadow.jsonl.gz > replay.json
python3 -I -S tools/house_twin.py shadow.jsonl --trial-dir ./saved-trial --trace steps.jsonl > comparison.json
```

Use a **completed local copy** of the extended version 1 JSONL recording. Multi-member gzip is supported. The short CSV lacks phase, battery and charger data. The optional trial directory supplies a saved `controller.log` to exclude actual takeover intervals, including an open-ended takeover. Without this log, the tool cannot identify trial periods from the recording alone. The optional trace creates a new file with eight rows per second and can be large.

#### Reading a replay

- Start with `input.compared_s`, `span_s`, `segments` and `excluded_s`. A file with 86,400 evenly spaced observations spans 86,399 seconds. The tool integrates only whole seconds between qualified observations and never extends the final sample. It breaks continuity on gaps over five seconds, invalid telemetry, conflicting meter pairs, source changes and trials. It skips idle periods without paired generation, generator operation and islanding. A 24-hour recording can therefore cover much less than 24 hours of comparison.
- Each continuous segment starts from the recorded SOC and a fresh modeled controller. SOC then evolves independently. `soc_end` belongs to the final segment. Energy totals cover all eligible segments. Missing hours have no entries. `hours[].start_s` is the UTC hour in Unix seconds for a recording or seconds from simulated midnight. Check each hour's `seconds` before comparing it with a full hour.
- `input.observed_wh` integrates recorded flows and reconstructed demand over the same seconds. With no qualifying data it is `null` and runs report `available: false`. `results` models Huawei on AC-Out for every run. Recorded generation bounds available PV, so the model cannot recover sunlight already lost to curtailment.
- [Reconstruction](tools/house_profile.py) assumes equal Huawei output on three phases and grid on AC-In 2. For upstream Huawei, load equals VE.Bus output and the signed upstream residual is meter power minus VE.Bus input plus one third of Huawei power per phase. For AC-Out Huawei, add that share to VE.Bus output instead. The residual can include timing differences and other circuits. It affects reported site exchange only. The simulated control loop uses the three Quattro inputs.
- Import and export split the signed sum of phases once per second. Separate phase exports can be much larger. `curtailed_wh` includes ramp and delay losses while online. `island_pv_off_wh` counts the separate outage loss. Check `unmet_wh`, `excess_wh`, peak export and `max_balance_error_w` alongside energy totals.

#### Model assumptions

The synthetic day uses the appliance and heating profile above, 14 kW peak Huawei availability, 4 kW peak DC solar and 87% initial SOC. During the half-hour outage Huawei is disconnected and each Quattro supplies its own phase. The model uses three 10 kVA / 8 kW converters at 95% efficiency and 16 US5000 modules. SOC uses 76.8 kWh nominal capacity. The 72.96 kWh usable reference is reported separately. A 20% modeled discharge floor and 14/16 kW net charge/discharge ceilings apply. Captured BMS and VE.Bus limits can further restrict charging, with DC solar counted once.

The simulated ESS proposes a limit every five seconds. As in the grid-return experiments, the three input targets share a 625 W margin above the grid setpoint. The model assumes a 90 s timer with a retained limit, a two-second response delay and 0.5% of 30 kW per second by default. These are experiment settings. The default model has no Dynamic ESS schedule. The optional schedule experiment below uses explicit targets. Neither model establishes register behaviour or validates electrical protection.

`baseline` uses guarded control. `forecast` adds recovery prediction, `reserve` adds the adaptive margin and `adaptive` combines both. Ordinary validated meter feedback can raise a limit after recovery ends. The additional discharge allowance and predictive steps still require recovery evidence. Check `predictions` before attributing differences to the forecast. When it is zero the corresponding policies can produce identical results.

#### Compare reserve policies

```bash
python3 -IS tools/house_twin.py --synthetic --responsive --soc-floor 80
python3 -IS tools/house_twin.py day.jsonl.gz --responsive --soc-floor 80 --trial-dir ./saved-trial
```

`--soc-floor` sets a fixed modeled discharge floor (5–100%, default 20%). It never adds energy when the starting SOC is below that floor. Choose the floor separately for each sensitivity run. A single GX reading cannot describe a whole day's Dynamic ESS schedule.

`--responsive` adds a fifth policy alongside the original four. It keeps a 30-second window of gross phase loads, total load and charging headroom after MPPT. A spread of 100 W or more in any of them cancels the adjustment. At least 900 W on every phase is treated as possible compressor demand. This heuristic cannot identify a heat pump. A changed reduction rate or lag above five seconds also blocks the adjustment.

- Under 3 kW of steady load, the experiment can reduce the adaptive reserve. It accounts for the configured ramp and observed reductions. Only AC charging already measured below 95% SOC can earn extra credit. `relaxed_s` counts seconds with a smaller margin.
- Under 3.5 kW of steady load, while discharging more than 200 W outside recovery, the controller can retain its rise hold across MPPT fluctuations within one 50 W band. Charge and discharge limits still have to match exactly. Every preview uses actual DC watts. A new ESS request and the current cap still limit any increase.

On the synthetic day at 0.5%/s, two seconds of delay and an 80% floor, Total import changed from 19.01 to 18.15 kWh and Per Phase from 18.99 to 18.04 kWh. Total export increased from 18.09 to 18.85 Wh. The peak stayed at 4,003 W in both modes. At a 20% floor, both modes imported slightly more and finished with higher SOC. Compare MPPT, final SOC, phase flows, export peaks and command counts before interpreting an increase in Huawei yield.

#### Anticipating load drops and replaying Dynamic ESS targets

```bash
python3 -IS tools/house_twin.py --synthetic --anticipate --soc-floor 80 \
  --dess tools/house_schedule.json --priority mppt
python3 -IS tools/house_twin.py --synthetic --anticipate --soc-floor 80 \
  --dess tools/house_schedule.json --priority ac --gradient 5
```

These independent options apply to the in-memory model. Replace `--synthetic` with a completed local capture to use the same filtering and segment boundaries as the other house studies. The original policy set remains the default.

- `--anticipate` compares just `responsive` and `anticipate` in both modes. Above 95% SOC the latter estimates the switchable three-phase load as three times the smallest phase if each carries at least 900 W. It scales the margin up to 35% of that estimate at full charge, rounded up in 250 W steps. Two comparable on/off cycles can raise that fraction to 75% near the predicted stop. The lead time includes the reduction ramp, delay and one ESS interval. After a drop of at least 2.4 kW near full charge, the model temporarily discounts AC charging while the inverter ramps down.
- The heuristic uses past samples only. It can confuse independent loads with a compressor. Check `predicted_stop_s` (time in the learned window), `risk_s` (time with a nonzero risk margin), trace fields and lost PV. The example day never qualified for a learned window. A separate three-cycle fixture with 70 s on and 30 s off qualified for the last 27 s of the third run at 0.5%/s.
- `--dess` follows a user-supplied schedule. [The example](tools/house_schedule.json) uses fictional buy/sell prices in UAH/kWh. Each slot ends at exclusive `end_s` from synthetic midnight or UTC midnight for recordings. Slots repeat daily through 86,400. Net DC power is paced towards `target_soc` over the remaining seconds. The floor, 14/16 kW limits, available load, modeled converters and charging evidence constrain the result. Surplus solar may overshoot the target. There is no scheduled battery sale. Island operation ignores the schedule. Check actual SOC at observed slot ends and `tracking_error_wh` against the constrained power goal.
- `--priority mppt` reserves DC solar first. `--priority ac` prioritizes AC charging when both sources compete for limited headroom. Both use the same DC balance. This experiment does not import VRM settings or reproduce Victron's optimizer.
- `dispatch.cost_uah` includes imports, export credits and 1.19 UAH per discharged DC kWh. For `matched_cost_uah` each segment ends with a virtual top-up to the highest ending SOC among runs in that invocation. The estimate uses 95% charging efficiency and the segment's last buy price. It does not change energy totals or assume that actual charging was possible. Compare within one invocation and check unmet load separately.

On the synthetic example at 0.5%/s, 2 s delay, MPPT first and an 80% floor, Total peak export fell from 3,996 to 2,700 W and export from 17.57 to 7.73 Wh. Huawei yield fell by 130 Wh, MPPT supplied 96 Wh more and matched cost rose from 140.98 to 141.10 UAH. Per Phase had no material net export in either run. Final SOC was 83.67% against an 80% target. The example uses synthetic grid-connected inputs during the drop.

#### Compare PV placement over the same captured intervals

```bash
python3 -IS tools/house_comparison.py day.jsonl.gz --trial-dir ./saved-trial \
  --soc-floor 80 --dess tools/house_schedule.json > placements.json
```

[house_comparison.py](tools/house_comparison.py) runs 16 grid-only cases, combining AC-Out (1) and AC-In 2 (2), Total (1) and Per Phase (2), 0.5 and 5%/s, and recorded or zero MPPT. `--dess` adds 16 cases with a supplied UTC SOC schedule. The example is hypothetical. Recording the Dynamic ESS active flag does not capture its plan. Each segment starts with recorded SOC, fresh command state and a fresh setpoint. Inspect `input.compared_s`, `segments`, excluded time, and `observed_wh` before comparing simulated energy. Do not scale these fragments to a full day.

The separate [rolling replay](docs/offline-checks.md#check-missed-exports-with-the-previous-meter-poll) in `rolling` uses the last distinct paired observation, current PV and the recorded placement. Compare it with `input.observed_wh` for the same intervals. It does not feed historical meter observations into the alternative dispatch policies.

The quick model uses synthetic five-second proposals, an assumed 90 s timer, a two-second inverter delay and a one-second AC setpoint delay after initialization. In grid-target cases it adds a 625 W import margin. AC-In 2 compensation uses the preceding PV observation. BMS bounds apply immediately. The MPPT comparison holds the battery charge ceiling fixed. Signed upstream residuals enter site accounting only. Compare `export_wh` with `export_without_residual_wh`. `phase_export_wh` sums outward flow on individual phases before netting. `curtailed_wh` includes ramp shortfalls relative to the captured PV trace. These simulations cannot establish the physical timer response or safe island operation.

#### Replay a house window with stock hub4control

Use the verified beta22 runtime and offline container options from the controller check above. Mount only the saved input file and, if needed, a saved trial directory read-only. The example expects the verified runtime in `$lab/root` and a saved capture in `$PWD/day.jsonl.gz`.

```bash
docker run --rm --pull=never --platform linux/amd64 --network none \
  --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --read-only \
  --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
  -v "$lab/root:/venus:ro" -v "$PWD/day.jsonl.gz:/day.jsonl.gz:ro" --entrypoint python3 \
  victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
  -B tests/integration/check_house_controller.py --mode 1 --capture /day.jsonl.gz \
  --segment 1 --offset 0 --seconds 60 --soc-floor 80 --policy responsive --trace
```

Use mode 2 for Per Phase. For a synthetic 9 kW load drop, omit the capture mount and replace the arguments after the script name with `--mode 1 --synthetic --offset 45270 --seconds 65 --full`. The synthetic window starts at 87% SOC unless `--full` selects 100%. Both start with a fresh controller. Captures use measured initial SOC. The real-time fixture supports initial SOC and a modeled floor of 20–100%.

For paired grid-only runs, replace `--policy responsive` with `--policy placement --position 1 --gradient 0.5`. Repeat on the same segment and offset with position 2, both modes and both gradients. This fixture verifies the advertised D-Bus position and controller ownership. It uses the same placement planner for both positions, without the separate AC-Out source-transfer policy or its recovery guards. It accepts continuous grid windows only. `source_position` describes the recording and `modeled_position` identifies the tested wiring. Inspect both the controller's requests and `accepted_loopback`. A request at rated power may require no simulated write.

The lab validates the file through EOF and selects one continuous grid segment (one-based), with a zero-based offset and at least 20 seconds. It rejects gaps, changed targets, disconnected inputs and short windows. Supply `--trial-dir` to exclude logged takeover intervals. The controller runs at wall-clock speed, so use the faster in-memory model for day sweeps. Only the selected window runs through stock ESS, private D-Bus, simulated Quattros and loopback FC16/FC03. The lab checks caller PIDs, feedback, command accounting and AC/DC balance. Recorded PV is rounded down to whole watts for the emulator. As in the day model, upstream residuals affect reported site exchange only. The BMS, MPPT and phase services are simulated.

The JSON summary includes startup. To isolate the 9 kW load drop at offset 45270, use `--trace` and integrate `max(0, -sum(grid_w))` from tick 32 inclusive. Count samples above 1 W. Allow enough time to finish the ramp. The following full-battery runs used an 80% floor and a two-second delay. Slower runs lasted 135 s and faster runs 65 s.

| Mode | Ramp | Peak after drop | Seconds exporting after drop | Export after drop |
| --- | ---: | ---: | ---: | ---: |
| Total | 0.5%/s | 7,585 W | 53 | 58.54 Wh |
| Per Phase | 0.5%/s | 7,430 W | 77 | 76.37 Wh |
| Total | 5%/s | 7,585 W | 8 | 10.61 Wh |
| Per Phase | 5%/s | 7,430 W | 8 | 10.52 Wh |

Controller timing can vary. A faster modeled response shortened export while the initial peak persisted. This grid-connected experiment cannot establish island safety or Huawei register behavior.

#### Controller ownership on the private bus

Add `--policy anticipate --guard-owner` to the house controller check to exercise the drop margin and ownership checks with the stock binary. The daily tariff schedule runs only in the in-memory study. Run `run_venus_test tests/integration/check_venus_ess.py` for competing clients, owner restart, a disappearing or replaced writer and an external limit on the loopback dongle.

The pinned controller issued 23 requests in each of four isolated runs. The model accepted all 92. These 120 s synthetic runs used offset 45270, full initial SOC, an 80% floor, a 0.5%/s ramp and a 2 s delay. Export starts at the 9 kW drop at tick 32. PV yield covers the whole window including preparation. Results vary with controller timing.

| Mode | Policy | Peak W | Seconds above 1 W | Export Wh | Huawei Wh |
| --- | --- | ---: | ---: | ---: | ---: |
| Total | responsive | 7,585 | 53 | 58.54 | 291.55 |
| Total | anticipate | 4,783 | 34 | 24.51 | 239.27 |
| Per Phase | responsive | 7,430 | 77 | 76.09 | 308.40 |
| Per Phase | anticipate | 4,783 | 55 | 33.97 | 248.41 |

The optional guard watches the unique owner of `com.victronenergy.hub4`. The pinned controller uses separate D-Bus connections to publish and to send limits. The fixture checks both process IDs against the launched child and binds the first verified writer. Loss or replacement of either connection, a foreign sender, an unexplained limit, communication loss after binding or an ambiguous command inhibits subsequent commands including renewals and fallback. Inspect `/Diagnostics/PowerLimit/Ownership` and `ReadbackWatts`. Reconnection cannot clear the latch within a run.

An external limit could represent a local export controller, FusionSolar or another Modbus client. A register value cannot identify its author, detect all same-value interventions or prevent a race after the last read. The experiment gives no hardware guarantee. It adds no control path to the installed driver.

#### Find and replay extreme Shadow events

Use a **completed local copy** of extended Shadow JSONL or multi-member gzip. The [scanner](tools/shadow_events.py) needs only Python. The [automatic replay](tests/integration/replay_shadow_events.py) scans the same file, then starts a fresh pinned beta22 controller for each selected window and mode. The example assumes the verified `$lab/root` above and a separate saved trial directory. Keep captures and reports outside the checkout.

```bash
python3 -IS tools/shadow_events.py "$capture" --trial-dir "$trial" > selection.json
docker run --rm --pull=never --platform linux/amd64 --network none \
  --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --read-only \
  --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
  -v "$lab/root:/venus:ro" -v "$capture:/day.jsonl.gz:ro" -v "$trial:/trial:ro" \
  --entrypoint python3 \
  victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
  -B tests/integration/replay_shadow_events.py /day.jsonl.gz --trial-dir /trial \
  --soc-floor 80 > events.json
```

Use absolute paths and a matching filename suffix inside Docker. Without a trial log omit the trial mount and both `--trial-dir` arguments. The scan then cannot identify takeover intervals. With the log, even an unfinished takeover excludes the affected time. Both commands read the capture through EOF before publishing results. Neither accesses a running recorder.

| Event | Ranking on eligible one-second samples |
| --- | --- |
| `load_drop_w` | Largest fall in reconstructed total demand from the preceding tick |
| `phase_spread_w` | Largest difference between the highest and lowest gross phase loads |
| `pv_ramp_w_s` | Largest absolute Huawei change divided by elapsed time between distinct paired readings. The report includes signed change and elapsed seconds |
| `combined_solar_w` | Highest sum of Huawei AC and MPPT DC power with both positive |
| `extra_discharge_w` | Recorded discharge above a simplified AC-Out reference of `max(0, (load − Huawei) / 0.95 − MPPT)` |
| `bms_derating_w` | Shortfall of battery voltage × BMS charge current limit below the modeled 14 kW ceiling. Effective VE.Bus headroom is reported separately |

The discharge reference assumes zero grid exchange. It ignores upstream circuits, a planned discharge and phase transfers. A positive score alone cannot establish avoidable loss or identify a cause. BMS statistics count eligible seconds and uninterrupted periods including the longest one. Asynchronous PV and GX observations can distort short steps.

- Default context is 60 seconds before and 40 seconds starting at the event. Set `--before` and `--after` independently from 10 to 300. Repeat `--event` to restrict categories. Check `input.compared_s`, exclusions and `seconds_per_mode` before starting a wall-clock replay.
- `observed` is the largest magnitude on qualified grid ticks. `selected` needs full context and a supported starting SOC of 20–100%. Ties use the earliest qualifying tick. Missing peaks and incomplete context remain explicit. A `lower-replayable-peak` is a smaller event with sufficient coverage. Time is UTC. Windows never cross gaps, source transfers, segment boundaries, topology or grid target changes. Overlaps share a single run per mode. Do not sum overlapping event energies.
- Replay defaults to both Total and Per Phase, `anticipate`, 0.5%/s and a 20% SOC floor. Set `--mode 1` or `--mode 2` for one mode, `--policy responsive` for the previous reserve, `--gradient 5` for a faster ramp or `--trace` for all rows. Ownership checks are always enabled. Each window uses synthetic AC-Out hardware, private D-Bus and loopback Modbus only.
- Compare the same event's before/after metrics across modes. Check `request_before_event`, `pre_event_ownership`, `pre_event_over_limit_w` and rejected requests. A controller may have issued a request while simulated AC power is still approaching the limit. Increase the lead-in for such events. The recorded discharge is separate from modeled discharge. If no window qualifies, `replay` is empty and no controller starts.

### Venus OS upgrade inventory

[venus_preflight.py](tools/venus_preflight.py) processes saved files only. Compare a before/after pair from the same site or run a partial check on an extended recording.

```bash
python3 -IS tools/venus_preflight.py --shadow day.jsonl.gz
python3 -IS tools/venus_preflight.py --snapshot after.json --before before.json
```

The optional one-shot [inventory exporter](tools/venus_snapshot.py) is separate from the driver. On a GX with the tools and extended Shadow Mode installed, `python3 -B tools/venus_snapshot.py --local-gx` prints one JSON snapshot using local file reads and D-Bus discovery and GetValue. It makes no Modbus requests and changes no settings. Save each snapshot separately outside the repository. Use `--driver-dir` if the tools and installed driver have different roots.

The report checks the v3.87 baseline or v3.90-beta22 with hub4control 1.4.6, startup entry, service link, monitoring-only interface, GX fields, AC inputs, ESS, DVCC, three Quattros, 16 battery modules, two MPPTs, Huawei and meter evidence. Site-specific Dynamic ESS expectations are 72.96 kWh and 14/16 kW. Vaillant needs a uniquely identified EEBUS device with a connection flag. Missing identifiers, package metadata or inventory fields remain unknown. A Shadow file supplies interval coverage and a check of the final sample only. It cannot confirm installed firmware, autostart or EEBUS. Review changes and regressions even if monitoring passes. A snapshot cannot prove successful reboot, active control, electrical safety or fallback.

#### Prepare and compare a v3.87 → v3.90-beta22 migration

This procedure is specific to the site above. The [offline report](tools/venus_upgrade.py) has no device connection, firmware installer, settings writer or automatic rollback. **Keep the existing GX installation running until the 42019 trial has ended, register restoration has been verified and the completed Shadow recording has been copied off the device.** The tool cannot verify these tasks.

1. **Run the isolated lab on the workstation.** Use the verified controller files and offline Docker function documented above. In a copy of `run_pv_controller`, change the script name to [check_venus_upgrade.py](tests/integration/check_venus_upgrade.py) and name the function `run_upgrade_lab`. Keep the network disabled and both mounts read-only.

   ```bash
   work=$(mktemp -d)
   run_upgrade_lab > "$work/lab.json" &&
     python3 -IS tools/venus_upgrade.py --lab "$work/lab.json"
   ```

   The lab checks Ukrainian and English Virtual Indicators and runs hub4control 1.4.6 against four synthetic sites on private buses. Monitoring on AC-In 2 must expose no limit path and receive zero calls. The simulated writable adapter must receive 8,950 W first in Total on AC-In 2 and AC-Out, and 5,950 W in Per Phase on AC-Out. The check includes sender PID, Double arguments, readback and modeled register recovery within 60 virtual seconds. A successful lab alone leaves overall monitoring `incomplete`.

2. **Collect a baseline only in an approved maintenance window.** Confirm local console access, the installed driver revision, a separate backup of any customizations including the Vaillant fix, and a way back to v3.87. Keep tools and their matching `src` tree separate from the installed driver. On the GX, point `--driver-dir` at that installation. Wait for synchronized time, stable grid operation and fresh extended Shadow data.

   ```bash
   python3 -B tools/venus_snapshot.py --local-gx \
     --driver-dir /data/dbus-huaweisun2000-pvinverter --backup-dir /data/venus-before
   ```

   Copy the **whole** new directory to `$work/before` off-device. Use a private, persistent location for long-term storage. The [bundle](tools/venus_backup.py) contains the snapshot, 15 selected settings (including the Modbus host, instances, language and timezone), Smart Meter history and a SHA-256 manifest. The directory is created with mode 0700 and files with 0600. Existing directories are refused. The manifest detects corruption. Keep the unencrypted bundle outside Git and PRs. It can contain device identifiers. Back up other GX configuration, driver files and credentials separately.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --lab "$work/lab.json"
   ```

   Check `stages.before` and `lab` separately. Resolve missing or failed checks before proceeding. Missing `after` is expected at this stage. A missing device fingerprint, unreadable setting or unavailable Vaillant connection needs independent verification. No step installs firmware.

3. **Verify a separately authorized update.** After reboot and stabilization, repeat the GX export with a fresh directory and copy it to `$work/after`. Run on the workstation.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --after "$work/after" \
     --lab "$work/lab.json" > "$work/comparison.json"
   ```

   Inspect `monitoring`, `regressions`, `lost_paths`, `missing_shadow`, `changed_fields` and `changed_settings`. The checks compare the same GX across distinct boots, driver files, direct D-Bus availability, Shadow telemetry, ESS and meter history. Firmware and package changes appear in the report. Review the actual values locally in the private copies. Repeat a capture in a new directory if two meter polls straddled the snapshot. Check for a connected Vaillant EEBUS device and verify fresh readings manually. Confirm today's totals, phase signs (+ import, − export) and updates in both GUI and VRM after leaving Remote Console. D-Bus channel flags cannot prove client rendering or message delivery.

4. **Plan for rollback.** On regression preserve diagnostics and keep inverter control disabled. Follow [Victron's Cerbo GX firmware instructions](https://www.victronenergy.com/media/pg/Cerbo_GX/en/firmware-updates.html). Confirm the stored backup actually contains v3.87 before selecting it. If unavailable, prepare the correct v3.87 image for the exact GX model and follow the manual SD/USB procedure. Settings may need recovery. Collect a new snapshot after rollback and compare with the original baseline.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --after "$work/after" \
     --rollback "$work/rollback" --lab "$work/lab.json"
   ```

   Omit `--after` if that boot was inaccessible. Inspect `stages.rollback` independently. A successful rollback preserves earlier failures in the report. Review any settings or history recovery manually to avoid overwriting newer meter readings. A zero exit code means the report was generated. Even a monitoring pass leaves `control_authorized` and `automatic_upgrade` false.

### Project layout

- `src/dbus_huaweisun2000_pvinverter/` - packaged Python source
- `tests/` - unit, property, state machine and integration tests
- `ci/` - coverage thresholds and comparison against the previous commit
- `tools/` - offline analysis and simulation utilities
- `service/` - run scripts used by the Venus OS init system
- `img/` - screenshots bundled with releases

### Local workflow

1. Install tooling and dependencies:

   ```bash
   python3.12 -m pip install --upgrade pip
   python3.12 -m pip install -e '.[dev]'
   ```

2. Run quality checks locally:

   ```bash
   black --check .
   flake8 .
   python3.12 tests/integration/check_pymodbus.py
   pytest --maxfail=1 --disable-warnings -q
   bash docker/test_install_uninstall.sh
   ```

3. Reproduce the GitHub Actions pipeline with [act](https://github.com/nektos/act):

   ```bash
   act -j ci
   # On Apple silicon you may need:
   act -j ci --container-architecture linux/amd64
   ```

4. See [CONTRIBUTING.md](CONTRIBUTING.md) for additional guidelines.

### Driver coverage and mutation tests

See the [validation history](docs/validation-history.md) for earlier results through `ccb30b9`.

Install the development dependencies and run these checks with Python 3.12. The tests use synthetic inputs, in-memory adapters and local TCP sockets. No GX connection, inverter address or private recording is required.

| Scope | Statements | Branches | Combined |
| --- | ---: | ---: | ---: |
| Driver (`src/`) | ≥ 99% | ≥ 98% | Report only |
| Offline tools (`tools/`) | Report only | ≥ 95% | ≥ 95% |

```bash
export PYTHONPATH="$PWD/src:$PWD/tools"
reports="$(mktemp -d)"
export COVERAGE_FILE="$reports/coverage"
python3.12 -m coverage run --branch --source=src,tools -m pytest -q &&
python3.12 -m coverage json -o "$reports/coverage.json" &&
python3.12 ci/quality.py "$reports/coverage.json" &&
python3.12 tools/mutate_driver.py > "$reports/mutations.json"
```

[CI](.github/workflows/python-ci.yml) checks each threshold against unrounded counts from a single run. [The checker](ci/quality.py) also verifies that the report covers every Python source file in both trees. The summary shows percentage-point changes against the first parent of the PR head or pushed commit when the earlier suite runs successfully. On a PR the current checkout includes GitHub's test merge. An unavailable comparison never bypasses the current thresholds. For local comparisons pass `--previous /path/to/earlier-coverage.json` to the checker.

The [monitoring contract](tests/monitoring_paths.txt) lists the D-Bus paths, initial Python value types and access flags of the PV service with meter diagnostics, health, Shadow and the power probe enabled. Review any change to this file against the public interface. Separate tests check live transitions and the read-only indicators. The [PyModbus loopback test](tests/integration/check_pymodbus.py) records the function code of every request and requires FC03 throughout its monitoring scenarios.

[Hypothesis tests](tests/test_power_properties.py) cover signed meter data, PV limits, invalid and stale measurements, daily energy, polling backoff and available charging power. The state machine mixes source transfers, missed commands, outages and restarts with a saved journal. For longer local runs use up to 20,000 examples per property and 500 sequences of up to 50 steps.

```bash
HUAWEI_STRESS=1 python3.12 -m pytest -q tests/test_power_properties.py --hypothesis-show-statistics
```

Hypothesis stores failures locally in `.hypothesis/` and prints reproduction data. Preserve a minimized failure as a regression test. The examples exercise software models and simulated devices. Physical inverter timing and recovery require separate validation.

The [mutation plan](tools/mutate_driver.py) targets selected comparisons, boundary conditions, signs and multiplications in the driver. It checks each original test module before changing one operator at a time in a temporary copy. A failing test names the detected change in `killed_by`. A broken baseline, collection failure, skip or timeout invalidates the run. Unreviewed survivors cause a nonzero exit. Reviewed equivalents remain in the raw survivor count. The score describes only the selected mutations and cannot establish device safety.

### Strict type checks

Run the type and complexity checks from the repository root with the development dependencies installed. CI flags functions with McCabe complexity above 10 in the driver and offline tools.

```bash
python3.12 -m mypy
python3.12 -m flake8 --select=C901 --max-complexity=10 src tools ci
```

The [mypy configuration](pyproject.toml) checks `src/`, `tools/` and `ci/` in strict mode for Python 3.12. The [local stubs](typings/) describe the subset of PyModbus, D-Bus, GLib and Victron APIs used here. They are for static analysis only and stay outside the driver package. Keep runtime validation for dynamic D-Bus values and recorded JSON. Run the private Venus integration checks when changing the platform bindings.

### Docker playground

Launch the simulator stack with:

```bash
docker compose -f docker-compose.dev.yml up --build
```

Run the heavier install/runtime/uninstall integration check with:

```bash
docker compose -f docker-compose.dev.yml -f docker-compose.install-test.yml up --build --abort-on-container-exit --exit-code-from venus
docker compose -f docker-compose.dev.yml -f docker-compose.install-test.yml down --volumes --remove-orphans
```

The playground pins the simulator to Modbus unit `1` explicitly, while the real driver default remains `0` until configured.

The install integration test enables Smart Meter indicators in the test container.
It checks that D-Bus reports 5800 W AC and 6200 W DC from the inverter alongside
−1050 W in Huawei diagnostics and +1050 W on the meter display. It checks
the daily totals, power directions, history labels, switch instance and absence of
period controls over D-Bus.
Visual acceptance on a GX display and VRM requires a live installation.
CI also runs a separate TCP compatibility test with the installed PyModbus library,
outside the pytest process that uses unit-test stubs. It checks client creation,
register reads, scaling, range reads, and Modbus exception handling against a
small server implemented with Python's standard library. The Venus container
upgrades dependencies to the newest versions allowed by `pyproject.toml` and runs
the same compatibility test before starting the driver, so an older package
preinstalled in the image cannot hide an incompatible dependency update.
CI audits installed dependencies with `pip-audit`, always cleans up the Compose
stack, and retains coverage, mutation results, audit results and failure logs for seven days.
Actions are pinned to commit SHAs and test images to digests; Dependabot checks
Actions, Python dependencies, and Compose images weekly.

---

## License

MIT License. See [LICENSE](LICENSE).

---

## Support

If this project helps you, you can support it by starring the repository, opening issues, joining discussions, or contributing code.

[![Buy Me a Coffee](https://img.shields.io/badge/☕_Buy_Me_a_Coffee-FE8133?style=for-the-badge&logo=buy-me-a-coffee&logoColor=white)](https://buymeacoffee.com/taras.kolodchyn)
[![Support via PrivatBank](https://img.shields.io/badge/🇺🇦_Support-via_PrivatBank-0057B7?style=for-the-badge&labelColor=FFD700&logo=paypal&logoColor=white)](https://www.privat24.ua/send/h21hq)

---

## Contributing

- Pull requests are welcome.
- Please read [CONTRIBUTING.md](CONTRIBUTING.md).
- Feedback, issues, and PRs are appreciated.

---

## Community

- [Discussions](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/discussions)
- [Report an Issue](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/issues)
