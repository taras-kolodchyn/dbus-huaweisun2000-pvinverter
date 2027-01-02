# Supply loss, transfers and recovery

[Technical guides](README.md) · [Private lab setup and shell helpers](venus-controller.md)

Run from the repository root. These experiments use simulated equipment or saved data. Keep the lab isolated from real devices.

## Power loss and site faults

```bash
python3 -I -S tools/simulate_power_faults.py --device-ttl 90 --sweep
python3 -I -S tools/simulate_power_faults.py --retained-limit --cutoff 20 --gradient 5
```

One synthetic 9 kW request at second zero limits a 30 kW inverter. `--cutoff` is the last online second. Complete Cerbo power loss stops both the planner and watchdog. An Ethernet outage leaves the controller running and reconnects at second 75. A simulated inverter reboot loses five seconds of feedback and clears the limit unless retention is selected. The report separates the hidden model's return time from the first observed confirmation. No network clients or hardware are used.

`--sweep` checks all 60 cutoff points for five timer settings and two expiry assumptions. With ideal automatic expiry, timers of 10, 30 and 60 seconds met the 60-second deadline in 60/60 cases each. Timers of 90 and 120 seconds met it in 3/60 each. With a retained limit, only the three cutoffs after the explicit release at second 57 succeeded for each timer. These are deterministic cases, not failure probabilities or measured Huawei behavior.

Separate AC-Out scenarios cover BMS loss, a zero charge allowance, a balanced 6 kW heat pump stopping at 14 kW PV and transfer to a generator. The pump case assumes a full battery and 8 kW remaining demand. The AC-only response model assumes a two-second delay and the selected ramp. Reverse power and unabsorbed energy describe exposure in the model. No physical protection or frequency response is assumed.

## Combined AC coupling emergencies

[simulate_ac_emergency.py](../tools/simulate_ac_emergency.py) runs entirely in memory. It combines the driver's diagnostic `VictronShadow` proposals, the offline ESS supervisor and watchdog, the simulated inverter and the three-Quattro power balance. It uses no real ESS controller, network, D-Bus, Modbus client or hardware configuration.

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

### Source-specific emergency recovery (offline only)

The examples above use `--policy legacy`. Select `--policy source` to compare the [alternative recovery policy](../tools/ess_source_recovery.py) on the same plant. This switch exists only in the simulator.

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

### Source transfers with the stock controller

[check_venus_recovery.py](../tests/integration/check_venus_recovery.py) uses the [pinned beta22 controller lab](venus-controller.md#test-with-the-victron-venus-os-390-controller). With the verified local root and isolated Docker options from `run_pv_controller`, replace the script name with `tests/integration/check_venus_recovery.py`. Run once with `--mode 1` and once with `--mode 2`.

The 60 s test verifies the sender PID of real hub4control calls on private D-Bus. It injects synthetic AC-Out telemetry, with grid on input 2, islanding at 12 s, a simulated controller interruption at 15 s, loss of BMS at 18 s, generator at 20 s, contradictory inputs at 27 s and grid return at 30 s. The interruption exercises loss of state and readback in the model. The Victron executable stays running. The fixture checks command arbitration and readback, without simulating electrical stability or opening a Modbus connection.

Only the opt-in laboratory service uses this interface. A stale or inconsistent snapshot or missing BMS requests zero. Grid calls cannot override local island demand or a generator cut. After transfer, three fresh proposals are required, each capped by synchronized phase measurements. Actual requests can arrive five seconds apart, so this lab and daily replay allow up to six seconds between proposals while valid grid evidence continues. The one-second emergency sweep still requires consecutive proposals.

#### Stock controller through the Smart Dongle

For the end-to-end variant, use the same verified local files and Docker isolation as above. In the definition of `run_pv_controller`, replace `check_venus_controller.py` with `check_venus_recovery.py`, then run both modes.

```bash
run_pv_controller --mode 1 --modbus
run_pv_controller --mode 2 --modbus
```

The stock beta22 controller sends PV and phase requests on private D-Bus. The lab checks sender PIDs, runs three simulated Quattros on grid, and routes the PV service's watt commands through paired FC16/FC03 sockets. Grid phase targets are discarded during source transfers. The island and generator use synthetic source and load inputs. This checks arbitration, not electrical stability. The fixture assumes 5%/s, a 2 s AC delay and a retained cap. The timer experiment below runs separately.

At second 12 the reply to the 3 kW island cut is lost. Readback at 13 must confirm the cap without another write, while AC is still higher. The dongle restarts at 15. BMS loss at 18 calls for zero through generator operation. The grid returns at second 30. After three new grid proposals the handoff uses the tightest bounded proposal. By default, stale L2 data at 55 calls for zero. A second restart at 57 followed by a different serial at 58 blocks further writes.

#### Battery discharge after grid return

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

#### Repeated transfers, changing loads and DC solar

Run the [synthetic comparison](../tools/simulate_grid_return.py) locally. Its 24 cases use identical 14 kW proposals every five seconds and 225 W per phase as synthetic input targets. The model covers Total and Per Phase, 0.5 and 5%/s ramps, initial SOC of 85 and 100%, and three charging priorities. It uses the existing 76.8 kWh nominal bank (16 × 4.8 kWh), a 20% model floor, three Quattros, a 51 V DC approximation, a 320 A discharge ceiling and a two-second Huawei delay. These are simulation inputs only.

```bash
python3 -IS tools/simulate_grid_return.py > comparison.json
python3 -IS tools/simulate_grid_return.py --trace > traces.json
python3 -IS tools/simulate_grid_return.py --full-shed > matched-step.json
```

For actual controller calls, use the isolated [`run_pv_controller` helper](venus-controller.md#test-with-the-victron-venus-os-390-controller) with the script name changed to [check_dynamic_return.py](../tests/integration/check_dynamic_return.py). This runs the pinned beta22 controller with paired loopback Modbus sockets. Choose `--priority mppt`, `ac` or `adaptive` and `--soc 85` or `100`. The adaptive policy defaults to MPPT priority. When measured AC and available DC generation together exceed load plus charge capacity, it lets DC solar yield during the AC ramp while still reserving the MPPT share of the next charge budget. The fixed AC policy gives rectified Huawei power first use of that budget. The model never sends an MPPT command to a device.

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

#### Six-second Huawei power forecast (offline experiment)

The [forecast](../tools/ess_forecast.py) estimates AC output after a proposed limit increase during grid recovery on AC-Out. It is off by default and only exists in the checked simulation. The first handoff, tighter requests, source protection and command lease still use the existing logic.

```bash
python3 -IS tools/compare_power_forecast.py --trace > pairs.json
python3 -IS tools/simulate_grid_return.py --forecast --trace > mixed.json
```

The [paired comparison](../tools/compare_power_forecast.py) repeats 24 scenarios with the usual 600 W step ceiling and the experimental policy. Each 90 s grid window follows a generator interval. Load starts at 2, 3 and 4 kW on the three phases. Half the trials drop to 1 kW total after 35 s. Both runs receive the same 5.4 kW proposals for handoff, then 9 kW proposals every five seconds. Targets stay at 225 W per phase with zero charge allowance. The plant varies ramp rate (0.5 or 5%/s) and response delay (1, 2 or 4 s) independently of the estimator.

For the isolated beta22 controller, use the recovery helper above with `check_venus_recovery.py` and `--mode 1 --modbus --recovery-seconds 90 --forecast`. Repeat with `--mode 2`. The mixed-source helper with `check_dynamic_return.py` also accepts `--forecast`. Omit the flag for a baseline. Controller request timing can vary between runs.

- Only acknowledged, settled rises with readback and at least two interior slope samples qualify. Estimates expire 60 s after the measured command. A gap, changed solar or DC budget, failed command, tighter limit or conflicting response invalidates the estimate. The lab knows currently available PV. It never reads future samples to select a command.
- A fresh request and three settled observations are required. A normal 600 W rise must fit within a five-second interval including the larger of the measured AC and readback delays. Otherwise the original rise filter applies. The forecast can authorize up to 3 kW on this 30 kW model. It checks the request, recovery cap, available PV, measured discharge, charge room after MPPT and projected grid flow each second. A drop above 50 W/s on any phase pauses a qualified rise. Smaller declines are extrapolated over six seconds.
- `recovery_s` counts seconds from grid return until discharge stays within 1 W of zero or the battery charges, with at least five final samples. It is null for an incomplete recovery or the paired load rejection. `prediction` scores AC output up to a gap or superseding command. Missing forecasts yield null errors. Zero error on a deterministic ramp says nothing about unexpected load changes.

**Load rejection remains a limitation.** At 5%/s and 2 s delay, the paired Total case recovers in 25 s instead of 69 s under constant load. With the abrupt 9 to 1 kW drop, peak net export rises from 5 to 7.4 kW and exported energy from 5.83 to 10.22 Wh. Both policies issue the cut on the first changed sample. More PV is already flowing before that sample. This experiment provides no zero-export guarantee.

#### Adaptive reserve and response history (offline only)

These optional AC-Out experiments leave the driver, ESS setpoint, device timer and Shadow Mode untouched. The [reserve](../tools/ess_adaptive.py) limits the modeled PV proposal. Quattros may supply part of the difference from the battery. A reserve of 1 kW does not guarantee 1 kW of measured import.

```bash
python3 -IS tools/compare_power_forecast.py --adaptive --trace > four-policies.json
python3 -IS tools/simulate_grid_return.py --adaptive --trace > adaptive-mixed.json
python3 -IS tools/stress_grid_return.py --cases 10000 --seed 390000 --workers 8 --save stress-results
python3 -IS tools/stress_grid_return.py --seed 391890 --trace > replay.json
```

The first comparison and [stress sweep](../tools/stress_grid_return.py) distinguish four policies. `baseline` retains the 600 W rise filter. `forecast` uses the original forecast. `reserve` adds headroom to the baseline. `adaptive` combines headroom and history-aware forecasting. For the mixed profile, `--adaptive` selects the combined policy, independently of MPPT priority. The same switch works in the isolated `check_dynamic_return.py` controller helper above.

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

#### Telemetry and timer experiments

Use the earlier `run_venus_test` helper with the cached image and loopback only.

```bash
run_venus_test tools/simulate_telemetry_faults.py
run_venus_test tools/simulate_telemetry_faults.py --balance
run_venus_test tools/simulate_dongle_timers.py --device-ttl 90
run_venus_test tools/simulate_dongle_timers.py
run_venus_test tests/integration/check_dongle_evidence.py
```

The [telemetry matrix](../tools/simulate_telemetry_faults.py) covers 11 cases at both ramp rates. The opt-in lab requires matching one-second timestamps for the BMS and, on grid, the meter and each phase. It compares phase sums against total power and a synthetic Victron PV estimate against FC03, with 50 W tolerance. An unchanged value with a fresh timestamp is allowed. Data frozen behind a falsely updated timestamp can escape detection. Invalid site data requests zero only when the device is identified and the recovery policy permits a command. Three new grid calls are required before raising the cap. A 3 kW charge budget falling to zero cuts the 9 kW request to the 6 kW load, preserving stricter requests. Two consecutive rises over 10 W above a confirmed cap block the run, as does a serial mismatch. These thresholds and synthetic measurements are for testing only.

The optional `--balance` matrix adds 48 loopback cases across Total and Per Phase, AC-Out and AC-In 2, and both ramp rates. With `check_balance=True`, the [guard](../tools/ess_telemetry.py) checks individual meter phases and net power against VE.Bus inputs. For AC-In 2 it subtracts one third of Huawei generation from each input. It estimates battery charging from both MPPTs and the three input/output differences, applying 95% efficiency separately in each direction. The fixture assumes balanced Huawei generation, no other upstream loads, no other DC consumers and synchronized one-second observations. Its 50 W tolerance is a simulation parameter.

Five faults cover a frozen meter with fresh timestamps, swapped phases, one stale MPPT, battery drift and a shared VE.Bus/meter bias. On disagreement the model drops queued increases and invokes the existing unknown-source policy. Raising a confirmed protected limit requires three new grid proposals. In this fixture the 7 kW load plus 4 kW charge budget minus 2.4 kW of DC solar permits 8.6 kW. Constant, consistent readings remain valid. Correlated faults that preserve all balances can escape detection. The installed driver is unchanged.

The [timer matrix](../tools/simulate_dongle_timers.py) uses a single accepted 9 kW command at second 0 by default. It compares five timer settings under continuous polling, an open but silent connection, Cerbo loss, Ethernet loss, a dongle restart and a two-second outage. Interruptions start at 7 s after the last read at 6 s. A restart here interrupts communication, leaving the inverter running. Each scenario ends at the configured timer plus 12 s.

| Assumed 42019 behavior at 90 s | Continuous reads | Open, silent | Sustained link loss |
| --- | ---: | ---: | ---: |
| From last watt command | 90 s | 90 s | 90 s |
| Reset on any successful FC03 | Held | 96 s | 96 s |
| Start on disconnect, cancel on reconnect | Held | Held | 97 s |
| Retain regardless of timer | Held | Held | Held |

`expires_s` records the hidden device transition. `observed_s` records the first successful read of the ceiling. A missing observation cannot establish retention. Continuous polling alone cannot distinguish the last three hypotheses if the limit stays in place. None of these runs identifies the behavior of a physical inverter.

### Compare device timer hypotheses

```bash
python3 -IS tools/compare_ess_timers.py --gradient 5 --cut 16
python3 -IS tools/compare_ess_timers.py --gradient 0.5 --cut 16
python3 -IS tools/simulate_ac_emergency.py --policy source --device-ttl 0 --fault cerbo --fault-at 16
```

Each comparison runs 121 synthetic 180 s cases. The model tests 10, 30, 60, 90 and 120 s with automatic expiry and with retention despite scheduled renewals. The separate zero setting models a persistent command without renewals. The normal grid ESS timeout still applies while connected. The zero option is confined to simulation and cannot be selected for a daylight trial.

Each supply includes continuous control, Cerbo loss at the selected second and a 15 s link outage. The grid adds a frozen meter. The island adds a pre-existing 1.5 kW cap. At 14 kW available PV and 1 kW demand per phase the unrestricted reference requires zero battery discharge. Commands exclude the pre-event setup. The report distinguishes hidden expiry, observed readback, grid export, unabsorbed power, generator backfeed and additional battery discharge.

`eligible_by_behavior` orders timers by command count within each hypothesis. `screened` requires no modeled deadline miss, off-grid expiry or release, or ownership conflict under every applicable hypothesis. This screen does not guarantee adequate power balance. With Cerbo lost at 16 s, no timer met the grid deadline across both expiry assumptions. A persistent command avoided off-grid expiry but sustained the tight cap, drawing 78.95 Wh from the battery in 180 s. No result changes a hardware setting.
