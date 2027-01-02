# PV strings and inverter health

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions)

This optional monitor publishes read-only paths under the existing PV inverter D-Bus service. It has no ESS writer or control path. It leaves Smart Meter indicators and the Shadow Mode capture format unchanged. It does not add a new GX or VRM screen.

## Configuration

The monitor is off unless a valid `/data/dbus-huaweisun2000-diagnostics.json` exists at service startup. An empty object `{}` enables raw readings without comparisons or extra reads. Omit the file to keep the original service. No configuration is installed automatically.

This example is synthetic. Replace its inputs, DC nameplate watts and time window with the actual layout before using comparisons.

```json
{
  "alarms": false,
  "groups": [
    {"inputs": [1, 2, 4], "wp": [1000, 2000, 1000], "window": [570, 900]}
  ]
}
```

- Each group must contain at least two distinct inputs from 1 through 24. Use the same orientation, tilt and comparable exposure within a group. Each input belongs to at most one group.
- The corresponding `wp` entries describe DC watts at standard test conditions. The example compares PV1, PV2 and PV4 from 09:30 inclusive to 15:00 exclusive. The window uses minutes since local midnight on the GX. Choose a period free of predictable shading. The driver cannot infer orientation or wiring from a current reading.
- `alarms` accepts only a JSON boolean. Unknown keys, duplicate inputs, invalid ratings and invalid windows disable the extension and produce a log entry. The GX GUI language selects Ukrainian or English. Changes take effect on the next poll.

## Reading string diagnostics

The connector reuses the 32016–32063 data already collected for the PV summary, including its timestamp. It makes no extra string requests. Slots represent register positions. An unused or zero-valued slot does not establish that a panel is connected.

| Relative to `/Diagnostics/Strings/<input>/` | Meaning |
| --- | --- |
| `Voltage`, `Current`, `Power` | V, A and calculated DC W. Invalid or stale data is unavailable. |
| `State` | `unassigned`, `missing`, `excluded`, `unstable`, `pending`, `normal`, `underperforming` or `possible-disconnect` |
| `Ratio` | Output per rated watt divided by the group reference. A value of 1 means equal specific yield. |
| `ComparedSecondsToday` | Observed interval length eligible for comparisons |
| `LostKWhToday` | Estimated DC shortfall during confirmed deficits, in kWh |
| `Declining` | Three consecutive daily means decreasing by at least 10% overall |

Only grouped slots get the last four fields. The reference is the median of the group, or the higher specific yield for a pair. An eligible sample requires all readings, at least 20% reference yield and agreement within 15% of the reference from at least half the group. Readings above 140% of declared watts are excluded. Comparisons require Huawei status 512, measured positive AC power below 98% of the measured rating, and the configured daylight window.

The monitor restarts confirmation after a gap over 12 seconds, a change in eligibility, or a reference jump over 15%. Repeated cached observations cannot extend evidence. Below 75% for five minutes suggests underperformance. At or below 3% for five minutes suggests a disconnected input. Only subsequent confirmed intervals contribute to the trapezoidal deficit estimate. The first five minutes, gaps, transitions and unobserved hours contribute nothing.

These thresholds are diagnostic heuristics. Persistent uneven shade, different module characteristics and unreported curtailment can resemble a fault. Two strings alone cannot identify which one has changed. The estimate cannot measure losses shared equally by all strings or predict additional AC yield.

## Inverter health

| Relative to `/Diagnostics/Health/` | Source or meaning |
| --- | --- |
| `Efficiency`, `Temperature`, `InsulationMOhm` | 32086–32088 in %, °C and MΩ from the extended live block |
| `Day`, `TemperatureMaxToday` | GX local date and maximum observed internal temperature |
| `InsulationDeclining` | Three daily means decreasing by at least 20% overall during status 512 |
| `ActiveCodes`, `FaultCode`, `Message` | Decoded alarm IDs, raw 32090 value and translated details. Missing readings remain explicit. |
| `AlarmTimestamp` | Unix time of the last alarm scan attempt, including incomplete scans |
| `History` | JSON array of up to 32 transitions, each containing Unix seconds, code and active flag |

The legacy live block ends at 32085. The next three readings remain unavailable on that fallback. The driver retains the existing Victron status mapping. It uses the [Huawei M3 register map](https://www.photovoltaikforum.com/core/file-download/318530/#page=20) and [alarm table](https://www.photovoltaikforum.com/core/file-download/318530/#page=87), issue 05. The available functions vary by model and firmware.

Only `"alarms": true` enables separate reads. This adds at most two FC03 requests per 60 seconds during normal operation, one for 32008–32010 and one for 32090. Each gets one attempt. An unsupported block is disabled independently for the process lifetime. An incomplete scan can add an event, but cannot clear a prior alarm. A mismatched Modbus response still invalidates the connection. Short events between polls can be missed.

Each trend requires at least 900 seconds of observations on each of three consecutive local dates including the current day. The baseline is a time-weighted mean. The trend is an observation, not an insulation safety assessment. The monitor never resets a hardware fault.

## Local history

The three-day aggregates and transition history use a separate checkpoint at `/data/dbus-huaweisun2000-health.json`, keyed by serial number, Modbus unit, timezone and configuration. Unknown serial numbers use memory only. Day changes and alarm transitions queue a checkpoint. Other changes normally wait up to five minutes before queuing. A restart can lose changes still in memory and never joins loss estimates across an unobserved interval. See [history recovery and storage diagnostics](history-storage.md) for details of the mirror and write retries.
