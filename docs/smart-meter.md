# Huawei Smart Meter monitoring

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions)

Monitoring is **off by default**. Enable it only if the SUN2000 exposes a meter through the same Modbus unit. To display live readings in GUI-v2 and VRM, run this command on a Cerbo GX with Venus OS v3.90 or later.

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
- The driver keeps up to 370 daily opening readings in `/data/dbus-huaweisun2000-meter.json` outside the installation directory. A restart reuses today's saved opening reading and ignores any previously saved period. A change of source or time zone starts a new history. During a storage failure the driver keeps the opening reading in memory and [retries in the background](history-storage.md).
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

## VRM on Mac still shows old controls

After upgrading or leaving Remote Console, VRM can keep a cached copy of the old panel. Close **Switches**, then open **Device list → Dashboard → Switches** for the same installation. Check that **Huawei Smart Meter** shows **Today** next to the kWh values and that the period controls have disappeared. Reopening the side panel alone may keep the cached view.

Якщо після оновлення на Mac залишилися старі кнопки, закрийте «Перемикачі» й відкрийте **Список пристроїв → Панель управління → Перемикачі**. Поруч зі значеннями у кВт·год має бути «Сьогодні». Перезапускати Cerbo не потрібно.

## Smart Meter diagnostics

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
