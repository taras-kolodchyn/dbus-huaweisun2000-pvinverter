# Shadow Mode diagnostics

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions) · [Capture and replay](shadow-replay.md)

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

Each pair requires an online three-phase meter, positive three-phase PV output, a valid inverter maximum and status 512 or 513. The meter reading must complete within three seconds of the start of the PV poll. The total must agree with the phase sum to within the greater of 5 W or 1% of the sum of absolute phase powers. Between meter polls the last pair keeps its original timestamp. Invalid readings clear estimates and reset both holds.

### When polling stalls

The installed service checks elapsed time once a second on the GLib main loop and again before processing each worker reply. It uses a monotonic clock, starting at the beginning of the PV read. Exactly 12 seconds is still valid.

- When a pair expires, `State` becomes `stale` and `PairIssue` becomes `pair-expired`. The meter values, both estimates and the grid estimate from Victron are cleared. Fresh PV alone cannot renew the meter reading. Island and generator calculations can still use fresh PV and GX data.
- When an in-flight cycle exceeds 12 seconds, the service reports `/Connected = 0` and `pv-expired`. It clears [live inverter readings](inverter-status.md#measurement-freshness), meter data, readiness and Shadow limits. The same applies to missing PV updates when the configured interval is shorter than 12 seconds. An intentional interval of 12 seconds or longer can expire the pair between polls without counting a link failure.
- The service discards the late reply and clears cached measurements once the worker returns. It uses a single Modbus worker. With a one-second polling interval, consecutive timeouts delay retries by 5, 10, 20 and then 30 seconds. Only fresh data can restore estimates.
- A previous PV reading may expire while the next request is still within its own deadline. The old values clear immediately on detection. A timely new result can restore them. If the new request also fails, the driver counts one failure for that cycle and applies one backoff step.
- If publishing the offline status fails, the driver retries on the next watchdog tick or worker completion. This retry uses no Modbus reads. A fresh publication supersedes an older pending invalidation. While D-Bus itself is unavailable, clients can still show the last values they received.

The watchdog also checks whether the worker has finished before its GLib notification arrives. If a notification was delayed, lost or rejected, the watchdog can collect the result once. The same deadline and failure rules apply. A late notification for that result has no effect on the next read.

Two read-only paths on the installed PV service track this behavior. Both reset on restart.

| Path | Meaning |
| --- | --- |
| `/Diagnostics/Poll/WatchdogCompletions` | Count of results collected by the watchdog, including expired or failed reads. This can increase when the timer simply runs before an idle callback. |
| `/Diagnostics/Poll/LastRecoveredStage` | Most recent stage collected this way, one of `pv`, `meter` or `probe`. Initially empty. |

### Supervised recovery

If the worker still owns an unfinished read more than **300 seconds** after the PV cycle began, the watchdog discards its completion handler and stops the main loop. This applies during PV, meter and readiness reads. The service allows up to five seconds for the worker to finish. Only the original process owns its socket. After shutdown the driver records a recovery journal and exits with a failure status. On a supervised installation, `supervise` starts a replacement after the old process exits. A standalone run exits and needs a new launch. A completed read with a lost notification still follows the normal late-reply path.

The journal at `/run/dbus-huaweisun2000-pvinverter-recovery.json` is local to this boot. Recovery waits 5, 30 and 120 seconds on successive attempts and admits at most three attempts in any rolling hour. A failed discovery also consumes an attempt. The replacement checks the configured host, port and unit before connecting. Serial, model and firmware must match before history restoration or service registration. The first valid PV sample must match the previous maximum if known. A healthy, orderly stop clears the journal.

An unreadable journal pauses discovery. If the driver cannot save the journal on shutdown, it waits and retries every minute. Check the service log, runtime storage and configured device. For a planned hardware or firmware replacement, stop the service, verify the new identity independently and archive any existing recovery journal before restarting. This file is separate from the update rollback journal and energy history.

The 300-second deadline never extends measurement validity. This check requires a responsive GLib loop and a supervisor. The [optional process watchdog](development.md#optional-process-watchdog) can also recover a blocked main loop. In this mode the driver saves the device identity before registering the service so forced termination can preserve the binding. Neither watchdog issues physical inverter commands.

## Victron source and battery diagnostics

With both Shadow Mode and meter monitoring enabled, the driver also reads [GX D-Bus values](https://github.com/victronenergy/venus/wiki/dbus) asynchronously every two seconds. It uses the active BMS and VE.Bus services selected by the GX and expects three Quattro phases and exactly two connected solar chargers with distinct device instances. The original Total and PerPhase comparisons remain independent of these additional inputs.

For each poll the driver selects GX services and resolves their unique D-Bus owners. It reads values from those owners, then verifies the selections, charger set and owners again. If a source changes during the poll, the driver discards the batch. A different owner between consecutive polls also clears the previous estimate. A replacement poll withdraws any pending estimate from an expired batch. The final check also re-reads the [control fields](../src/dbus_huaweisun2000_pvinverter/gx_schema.py) from the pinned owners, including both charge limits, BMS control, SOC, source, input, ESS settings and device connection states. A mismatch withdraws the estimate and its charge budget. These checks add local D-Bus traffic only.

The reader groups fields under `/Dc/Battery`, `/DynamicEss`, `/Settings/SystemSetup`, `/Settings/CGwacs`, VE.Bus `/Ac` and each charger's `/Dc/0`. A branch with one required field uses the individual path. The driver never requests the entire service. It falls back to individual reads on the same unique owner if the tree method or object is unsupported. A malformed or incomplete dictionary invalidates the current observation and selects individual reads for that branch on the next poll. Timeouts invalidate the batch. The driver remembers only branch availability and field counts for pinned owners. When the last reply contained more than four fields per requested value, the reader uses individual paths for that pass. This keeps sparse verification reads small on large service trees.

The driver listens for `PropertiesChanged` and `ItemsChanged` from the selected services. A charge-limit change, disconnection, change of active BMS or VE.Bus, new AC source or input, or change in charger identity withdraws the held Victron estimate and charge budget when GLib handles the signal. This also invalidates pending replies. `NameOwnerChanged` covers the selected services and changes to the solar charger set. Repeated identical values and notifications from standby batteries leave the estimate alone. Both reads also check state of charge (SOC).

A signal from the selected system service that crosses the 100% SOC boundary in either direction or reports invalid SOC immediately withdraws the estimate. This applies even if the BMS and VE.Bus current limits stay constant. Ordinary changes below 100% and repeated 100% notifications leave a qualified estimate alone. The next verified full-battery sample has zero charge budget. Grid and island estimates require two fresh synchronized observations to resume. The generator policy still targets zero on a verified generator input.

The driver registers each of 22 signal subscriptions independently. Two cover `NameOwnerChanged` and `ItemsChanged`. The other 20 watch `PropertiesChanged` on individual paths. Inspect the read-only fields under `/Diagnostics/GXSignals/` when Shadow Mode is enabled.

| Field | Meaning |
| --- | --- |
| `Expected`, `Active`, `Complete` | Required and registered counts. Only a complete set produces `Complete = 1`. |
| `NameOwnerChanged`, `ItemsChanged` | Each reports 1 for a registered receiver or 0 for a missing receiver. |
| `PropertiesChanged/Info/MaxChargeCurrent`, `PropertiesChanged/Dc/Battery/Soc` and the other watched paths | Per-path registration status, shared by all selected services that use that path. |

If a subscription fails, the reader still checks values twice. The Victron estimate withholds `Target`, `Limit` and `ChargeBudget` while any receiver is missing. Look for `Reason = signal-coverage` when PV data is available. The independent meter-only estimates continue. The driver retries only missing subscriptions on the first eligible poll after 2, 4, 8, 16 and then 30 seconds between attempts. Disconnecting the bus revokes pending reads and clears registration state. Reconnecting a real system bus may require a service restart. A complete set confirms registration only. It cannot prove that a device emitted every change or GLib handled it on time.

If D-Bus rejects a subscription after installing the local callback, the driver disables that callback and tries to remove it. A failed removal leaves one inactive receiver for that rule. At the next retry the driver must finish cleanup before adding another receiver. The same rule applies to failed removal during a disconnect. An old callback cannot revoke the estimate of a later session. A rule with unresolved cleanup continues to report 0. If cleanup never succeeds, the affected estimate stays unavailable until the connection is replaced or the service restarts.

A signal can only withdraw an estimate. In a simulated 300 ms BMS disconnection between GX polls, the first event cleared the 11,950 W estimate and 13,000 W charge budget. Reconnection alone left the limit empty. Two fresh synchronized observations were required. A change that reverses between reads without a delivered signal can go undetected.

Grid and island estimates resume after two fresh, synchronized observations. A GX reply alone cannot qualify a Huawei sample taken during the interruption. In the private D-Bus test a transfer from a 320 A BMS limit to 0 A clears the simulated 11,950 W limit before the new 8,950 W estimate appears. These values depend on the synthetic load and generation.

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
