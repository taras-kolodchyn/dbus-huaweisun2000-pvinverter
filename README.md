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
- Optional [Huawei Smart Meter indicators](#huawei-smart-meter-monitoring) on the GX and VRM Switches panes
- Optional [Shadow Mode](#shadow-mode) to compare two power limits using existing PV and meter readings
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

Open **Switches → Huawei · Energy period** on the GX display, in Remote Console or on the VRM dashboard. Tap the button below a numbered period. **●** marks the active choice. All three displays share the selection and show the results in **Huawei Smart Meter**. On the landscape GX display, swipe left from the readings to see the full button group.

The panel follows **Settings → General → Language** on the GX. Select **Українська** to show Ukrainian labels on all three displays. The driver uses English for other languages or when the GX language is unavailable. There is no separate driver language setting. The driver reads `/Settings/Gui/Language` and updates labels when it changes, without restarting, polling the meter again or changing the selected period or history.

Щоб увімкнути українські підписи, виберіть **Українська** в налаштуваннях мови Cerbo GX. Відкрийте **Перемикачі → Huawei · Період обліку**. На Cerbo проведіть ліворуч від показників до кнопок. Натисніть кнопку під назвою потрібного періоду — **Сьогодні**, **Учора**, **Цей тиждень**, **Цей місяць**, **Цей рік** або **За весь час**. У деяких версіях Victron кнопка має напис **Преса**. Крапка **●** позначає вибраний період.

Показники залишаються в групі **Huawei Smart Meter**. Дати в історії показано у форматі ДД.ММ. Наприклад, **29.12 08:57–24:00 · Частково** означає, що перший збережений показ за 29 грудня отримано о 08:57. Дані до цього часу в підсумок не входять.

| Energy period | What the panel shows |
| --- | --- |
| **Today** (initial default) | Today's import, export and balance in kWh, plus live total and phase power in W, grid frequency in Hz and meter status |
| **Yesterday** | Import, export and balance for the previous local calendar day, or **No data** if the required readings are missing |
| **This week**, **This month**, **This year** | Import, export and balance from the start of the period through the latest sample |
| **All time** | The meter's cumulative import, export and balance |

Only **Today** shows instantaneous measurements. Switching back restores the latest values without an extra meter request. The meter supplies energy counters for the whole site. The driver does not record historical energy per phase.

**On both displays, positive power means import and negative power means export.** This applies to the total and each phase. Imported and exported energy are separate non-negative amounts in kWh. **Balance = import − export**. A balance of +3 kWh means net import of 3 kWh. A balance of −3 kWh means net export of 3 kWh.

- Each live power row shows its own direction, **Import**, **Export** or **No net flow** at zero watts. A phase can export while the site imports overall.
- A negative total, phase power or net energy balance has a green bullet and green text on the local GX display. VRM Switches shows a star (✳️), green on macOS. VRM Remote Console uses the same remote label and renders the star in its normal text color. A negative balance describes the selected period, even when the site is importing power right now.
- In **Today**, **Grid frequency** shows the meter status beside the Hz reading. If frequency is unavailable, the **Meter** row shows the status on its own. This keeps the readings, including **Energy history**, within two columns of five on the landscape GX layout. The six buttons occupy a separate group.
- Calendar periods use the GX time zone at driver startup. The driver uses GLib on Venus images without Python's `zoneinfo` and falls back to OS local time if neither can resolve the configured zone. Weeks begin on Monday. The driver subtracts the first paired counter reading at the start of a period from the latest reading. **All time** uses the meter's cumulative counters directly.
- The driver saves the selected period and up to 370 daily opening readings in `/data/dbus-huaweisun2000-meter.json` outside the installation directory. It writes when a new day starts, the selection changes or a counter reset is confirmed. If storage fails, monitoring continues in memory. A change of source or time zone starts a new history.
- Unavailable measurements disappear until valid data returns. Meter status stays visible in **Today** even during a loss of communication. These indicators do not add a grid tile or historical charts in VRM Advanced.

**Energy history** appears once for the three energy totals when the selected period is incomplete or unavailable. Times use the GX clock, rounded down to the minute. The first reading within two minutes of midnight counts as the day boundary. A later start or a missing opening date shortens the period. The driver never fills gaps by estimating energy from instantaneous power.

| Example on the panel | What the totals cover |
| --- | --- |
| **Since 29 Dec 08:57** · Partial | The first minute of recording, or a repeated clock hour where the end time would look earlier than the start |
| **29 Dec 08:57–11:11** · Partial | The first available reading through the latest one on the same day |
| **29 Dec 08:57–31 Dec** · Partial | The first available reading through the latest reading on 31 December |
| **29 Dec 08:57–24:00** · Partial | Yesterday's readings from 08:57 to the midnight boundary |
| **28 Dec** · No data | Yesterday's opening reading or the following midnight reading is missing. The energy rows stay hidden. |

When there is no valid current sample, the panel uses the period name in place of a date. Complete periods and **All time** need no extra history row.

| `--smart-meter` | What the driver publishes |
| --- | --- |
| `0` (default) | No meter requests or meter paths |
| `1` | Read-only diagnostics on the PV inverter service |
| `indicators` (stored as `2`) | Diagnostics and live indicators using the same readings |

The mode persists at `/Settings/HuaweiSUN2000/SmartMeter`. Changing it restarts the driver. Returning to mode `1` removes the indicators and keeps diagnostics available.

In indicator mode the driver registers `com.victronenergy.switch.huawei_smart_meter` with read-only [Generic Inputs](https://github.com/victronenergy/venus/wiki/dbus#generic-input-api) and six momentary buttons. Only the display period is writable.

- `/SwitchableOutput/output_2/State` through `output_7/State` correspond to **Today** through **All time**, in the order above. A press (1) selects a period. A release (0) only clears the button, even if another period has since been selected.
- Existing clients can still read or set `/SwitchableOutput/output_1/Dimming`, the zero-based index (0–5). The old dropdown is hidden on both interfaces. Use this index for the current selection because button states return to zero.

LocalSettings assigns a separate `switch` device instance. No Node-RED flow or GUI patch is required. The driver creates no `grid` or `acload` service, changes no ESS settings and sends no Modbus writes. PV power, yield and inverter status keep their original sources.

In `indicators` mode a single worker reads the inverter and meter in sequence on the existing connection. The GX can answer period requests while a read is pending. Until the next sample arrives, the display uses the latest available readings. On Venus OS with grouped D-Bus updates, each valid selection that reaches the driver republishes the values, labels, status and visibility of all ten VRM rows. This also works when the requested period is already active. A retry does not poll Huawei or rewrite history. Regular samples still send only changed fields.

#### VRM on Mac still shows the previous period

First check the period labels next to the kWh values and the **Energy history** dates. If recording began on 29 December, **This month** and **This year** can show the same totals on 30 December. Both start at the first available reading. The labels should still change when you switch periods.

After leaving Remote Console or upgrading the driver, **Switches** can keep an older snapshot even while the main VRM graph updates. Bring VRM to the foreground, close **Switches**, then open **Device list → Dashboard → Switches** for the same installation. Selecting the active Dashboard again or reopening only the side panel may keep the stale snapshot. Confirm the selected period before trying another click. **Today** shows live readings when the meter is online. **Yesterday** hides them.

На Mac активуйте вікно VRM, закрийте «Перемикачі» й відкрийте **Список пристроїв → Панель управління → Перемикачі**. Звірте «Період обліку» та підписи біля значень у кВт·год. Для цього не потрібно перезапускати драйвер або Cerbo.

The driver cannot reconnect a stalled VRM panel or act on a click that never reaches the GX. To isolate a missed selection on an existing [GX MQTT connection](https://github.com/victronenergy/dbus-flashmq#write-requests), use the switch instance, which can differ from the PV instance.

1. Select **Yesterday** from **Today**. Look for a press (1) and release (0) on `W/<portal-id>/switch/<instance>/SwitchableOutput/output_3/State`. A missing press at the GX means the command did not reach that broker.
2. Check for index 1 on `N/<portal-id>/switch/<instance>/SwitchableOutput/output_1/Dimming` and on the same D-Bus path. If both report 1 while VRM keeps the old period, refresh the client as described above.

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

### Capture and replay samples

While Shadow Mode is active, the optional GX utility reads the entire diagnostics group in a single D-Bus call per poll. It prints only new pairs to standard output and stops on an inactive or stale reading. The driver keeps no Shadow Mode history on disk.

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

- `silence` (default) repeats the same ESS value every 5 seconds through second 20. Each repetition renews the 60-second ESS deadline. Device renewals stop at second 70 so the assumed 10-second device timer expires by second 80. If readback still shows the old limit at the deadline, the planner proposes the capped fallback.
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

The simulator normally assumes expiry after 10 seconds. Use `--retained-limit` to test a device that keeps the limit until explicitly released. The simulated supervisor retains a JSON record in memory across replacement of the planner. `hang` assumes takeover after three missed ticks. `reboot` assumes no access during seconds 21–35. Once access returns, recovery checks the simulated device, original ceiling, last proposed limit and record age. Two consecutive matching readings allow one release to the original ceiling. Two readings at that ceiling confirm restoration. A missing confirmation leaves the attempt unverified. `conflict` introduces an external limit during the outage and blocks recovery. Only a fresh ESS request after recovery can resume control.

This is a watt-limit simulation. There is no persistent watchdog on the GX. A matching numeric limit alone cannot prove ownership on physical hardware. Device expiry, takeover, response delays, grid protection, off-grid operation and actual Venus OS 3.90 firmware remain unverified.

#### Analyze a local daylight trial

Use a copied directory containing `controller.log`, `summary.json` and the `.plan`, `.result` and `.restored` files for both A and B. The tools only read these files. Keep site data outside the repository.

```bash
python3 -I -S tools/analyze_ess_trial.py /path/to/copy
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg A
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg B --scenario disconnect --retained-limit
```

The analyzer expects the 30 kW trial with a 10% reduction, gradients of 0.5 and 5%/s and initial raw values `40125=1000`, `40126=30000`, `42014=0`, `42017=500`, `42019=0`. The JSON report checks each restoration record against its plan, checks the pairing window and compares the return to baseline. It reports the write acknowledgement, first matching limit read, first power drop of at least 3% of baseline and two consecutive samples within 1% of baseline around the target. Overlapping arrival intervals give an inconclusive comparison.

Check `issues` and `profiles` before using the results. Incomplete or inconsistent evidence prevents calibration. For each usable leg, the analyzer fits a delay at the configured slope using sample completion times. It skips profiles without an intermediate power measurement or with a root mean square error above the target tolerance. The simulator uses the measured acknowledgement, first limit read rounded up to whole seconds and fitted delay. These estimates include polling latency. The simulator keeps the synthetic loads, independent ceiling and confirmation window.

#### Optional private D-Bus check

With the project's Venus Docker image already cached, run the integration check on a fresh private bus. It exercises repeated `SetValue` calls, invalid input, readback, expiry and link loss. The simulated item handles each call because the normal change callback skips identical values.

The check also runs the driver with synthetic PV and meter inputs, verifies that Shadow Mode rejects writes, captures a paired reading and replays it offline.

On the same private bus, the check switches the GX language between Ukrainian and English, retries the current period and verifies that historical views hide live data even after a missed update. It also holds each simulated Modbus read open while switching periods, then checks offline backoff and recovery.

```bash
docker run --rm --pull=never --network none --read-only --tmpfs /tmp --tmpfs /run \
  -v "$PWD:/workspace:ro" -w /workspace --entrypoint python3 \
  victronenergy/venus-docker:latest@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
  -B tests/integration/check_venus_ess.py
```

### Project layout

- `src/dbus_huaweisun2000_pvinverter/` - packaged Python source
- `tests/` - self-contained unit tests with lightweight stubs
- `service/` - run scripts used by the Venus OS init system
- `img/` - screenshots bundled with releases

### Local workflow

1. Install tooling and dependencies:

   ```bash
   python3.12 -m pip install --upgrade pip
   python3.12 -m pip install '.[dev]'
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
−1050 W in Huawei diagnostics and +1050 W on the meter display. It switches
through all six buttons over D-Bus, checks the active marker, power directions, import, export, balance,
history labels and the assigned switch instance, and rejects an invalid index.
Visual acceptance on a GX display and VRM requires a live installation.
CI also runs a separate TCP compatibility test with the installed PyModbus library,
outside the pytest process that uses unit-test stubs. It checks client creation,
register reads, scaling, range reads, and Modbus exception handling against a
small server implemented with Python's standard library. The Venus container
upgrades dependencies to the newest versions allowed by `pyproject.toml` and runs
the same compatibility test before starting the driver, so an older package
preinstalled in the image cannot hide an incompatible dependency update.
CI audits installed dependencies with `pip-audit`, always cleans up the Compose
stack, and retains coverage, audit results, and failure logs for seven days.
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
