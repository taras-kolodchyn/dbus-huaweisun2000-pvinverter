# AC coupling and home energy replay

[Technical guides](README.md) · [Private lab setup and shell helpers](venus-controller.md)

Run from the repository root. These experiments use simulated equipment or saved data. Keep the lab isolated from real devices.

## AC-coupled load rejection on AC-Out-1

The [offline power-balance model](../tools/simulate_ac_coupling.py) starts with a balanced load matching PV generation. At second zero the load drops to the selected values. The default case has no grid, generator, remote control or assumed frequency protection. It uses a 30 kW three-phase PV inverter producing 14 kW, one Quattro 48/10000/140 per phase, a full nominal 48 V 1,600 Ah battery, zero charge permission and zero MPPT power.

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

## One day on AC-Out with Total and Per Phase

[simulate_home_day.py](../tools/simulate_home_day.py) runs the same synthetic 24 hours twice in one-second steps. It uses the offline ESS planner and inverter model in memory. It makes no network, D-Bus or Modbus calls.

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

## Home model with extended Shadow Mode import

To fit the Quattro model from observed AC and DC flows and check its errors on later segments, see [Calibrate the house model](offline-checks.md#calibrate-the-house-model).

[house_twin.py](../tools/house_twin.py) compares four policies in both Total and Per Phase. Each of the eight runs has its own battery state, inverter, limit and response history. The tool runs in memory with a local file or a synthetic day. It never connects to D-Bus, Modbus or a live recorder.

```bash
python3 -I -S tools/house_twin.py --synthetic > home.json
python3 -I -S tools/house_twin.py --synthetic --gradient 5 --delay 2 > fast.json
python3 -I -S tools/house_twin.py shadow.jsonl.gz > replay.json
python3 -I -S tools/house_twin.py shadow.jsonl --trial-dir ./saved-trial --trace steps.jsonl > comparison.json
```

Use a **completed local copy** of the extended version 1 JSONL recording. Multi-member gzip is supported. The short CSV lacks phase, battery and charger data. The optional trial directory supplies a saved `controller.log` to exclude actual takeover intervals, including an open-ended takeover. Without this log, the tool cannot identify trial periods from the recording alone. The optional trace creates a new file with eight rows per second and can be large.

### Reading a replay

- Start with `input.compared_s`, `span_s`, `segments` and `excluded_s`. A file with 86,400 evenly spaced observations spans 86,399 seconds. The tool integrates only whole seconds between qualified observations and never extends the final sample. It breaks continuity on gaps over five seconds, invalid telemetry, conflicting meter pairs, source changes and trials. It skips idle periods without paired generation, generator operation and islanding. A 24-hour recording can therefore cover much less than 24 hours of comparison.
- Each continuous segment starts from the recorded SOC and a fresh modeled controller. SOC then evolves independently. `soc_end` belongs to the final segment. Energy totals cover all eligible segments. Missing hours have no entries. `hours[].start_s` is the UTC hour in Unix seconds for a recording or seconds from simulated midnight. Check each hour's `seconds` before comparing it with a full hour.
- `input.observed_wh` integrates recorded flows and reconstructed demand over the same seconds. With no qualifying data it is `null` and runs report `available: false`. `results` models Huawei on AC-Out for every run. Recorded generation bounds available PV, so the model cannot recover sunlight already lost to curtailment.
- [Reconstruction](../tools/house_profile.py) assumes equal Huawei output on three phases and grid on AC-In 2. For upstream Huawei, load equals VE.Bus output and the signed upstream residual is meter power minus VE.Bus input plus one third of Huawei power per phase. For AC-Out Huawei, add that share to VE.Bus output instead. The residual can include timing differences and other circuits. It affects reported site exchange only. The simulated control loop uses the three Quattro inputs.
- Import and export split the signed sum of phases once per second. Separate phase exports can be much larger. `curtailed_wh` includes ramp and delay losses while online. `island_pv_off_wh` counts the separate outage loss. Check `unmet_wh`, `excess_wh`, peak export and `max_balance_error_w` alongside energy totals.

### Model assumptions

The synthetic day uses the appliance and heating profile above, 14 kW peak Huawei availability, 4 kW peak DC solar and 87% initial SOC. During the half-hour outage Huawei is disconnected and each Quattro supplies its own phase. The model uses three 10 kVA / 8 kW converters at 95% efficiency and 16 US5000 modules. SOC uses 76.8 kWh nominal capacity. The 72.96 kWh usable reference is reported separately. A 20% modeled discharge floor and 14/16 kW net charge/discharge ceilings apply. Captured BMS and VE.Bus limits can further restrict charging, with DC solar counted once.

The simulated ESS proposes a limit every five seconds. As in the grid-return experiments, the three input targets share a 625 W margin above the grid setpoint. The model assumes a 90 s timer with a retained limit, a two-second response delay and 0.5% of 30 kW per second by default. These are experiment settings. The default model has no Dynamic ESS schedule. The optional schedule experiment below uses explicit targets. Neither model establishes register behaviour or validates electrical protection.

`baseline` uses guarded control. `forecast` adds recovery prediction, `reserve` adds the adaptive margin and `adaptive` combines both. Ordinary validated meter feedback can raise a limit after recovery ends. The additional discharge allowance and predictive steps still require recovery evidence. Check `predictions` before attributing differences to the forecast. When it is zero the corresponding policies can produce identical results.

### Compare reserve policies

```bash
python3 -IS tools/house_twin.py --synthetic --responsive --soc-floor 80
python3 -IS tools/house_twin.py day.jsonl.gz --responsive --soc-floor 80 --trial-dir ./saved-trial
```

`--soc-floor` sets a fixed modeled discharge floor (5–100%, default 20%). It never adds energy when the starting SOC is below that floor. Choose the floor separately for each sensitivity run. A single GX reading cannot describe a whole day's Dynamic ESS schedule.

`--responsive` adds a fifth policy alongside the original four. It keeps a 30-second window of gross phase loads, total load and charging headroom after MPPT. A spread of 100 W or more in any of them cancels the adjustment. At least 900 W on every phase is treated as possible compressor demand. This heuristic cannot identify a heat pump. A changed reduction rate or lag above five seconds also blocks the adjustment.

- Under 3 kW of steady load, the experiment can reduce the adaptive reserve. It accounts for the configured ramp and observed reductions. Only AC charging already measured below 95% SOC can earn extra credit. `relaxed_s` counts seconds with a smaller margin.
- Under 3.5 kW of steady load, while discharging more than 200 W outside recovery, the controller can retain its rise hold across MPPT fluctuations within one 50 W band. Charge and discharge limits still have to match exactly. Every preview uses actual DC watts. A new ESS request and the current cap still limit any increase.

On the synthetic day at 0.5%/s, two seconds of delay and an 80% floor, Total import changed from 19.01 to 18.15 kWh and Per Phase from 18.99 to 18.04 kWh. Total export increased from 18.09 to 18.85 Wh. The peak stayed at 4,003 W in both modes. At a 20% floor, both modes imported slightly more and finished with higher SOC. Compare MPPT, final SOC, phase flows, export peaks and command counts before interpreting an increase in Huawei yield.

### Anticipating load drops and replaying Dynamic ESS targets

```bash
python3 -IS tools/house_twin.py --synthetic --anticipate --soc-floor 80 \
  --dess tools/house_schedule.json --priority mppt
python3 -IS tools/house_twin.py --synthetic --anticipate --soc-floor 80 \
  --dess tools/house_schedule.json --priority ac --gradient 5
```

These independent options apply to the in-memory model. Replace `--synthetic` with a completed local capture to use the same filtering and segment boundaries as the other house studies. The original policy set remains the default.

- `--anticipate` compares just `responsive` and `anticipate` in both modes. Above 95% SOC the latter estimates the switchable three-phase load as three times the smallest phase if each carries at least 900 W. It scales the margin up to 35% of that estimate at full charge, rounded up in 250 W steps. Two comparable on/off cycles can raise that fraction to 75% near the predicted stop. The lead time includes the reduction ramp, delay and one ESS interval. After a drop of at least 2.4 kW near full charge, the model temporarily discounts AC charging while the inverter ramps down.
- The heuristic uses past samples only. It can confuse independent loads with a compressor. Check `predicted_stop_s` (time in the learned window), `risk_s` (time with a nonzero risk margin), trace fields and lost PV. The example day never qualified for a learned window. A separate three-cycle fixture with 70 s on and 30 s off qualified for the last 27 s of the third run at 0.5%/s.
- `--dess` follows a user-supplied schedule. [The example](../tools/house_schedule.json) uses fictional buy/sell prices in UAH/kWh. Each slot ends at exclusive `end_s` from synthetic midnight or UTC midnight for recordings. Slots repeat daily through 86,400. Net DC power is paced towards `target_soc` over the remaining seconds. The floor, 14/16 kW limits, available load, modeled converters and charging evidence constrain the result. Surplus solar may overshoot the target. There is no scheduled battery sale. Island operation ignores the schedule. Check actual SOC at observed slot ends and `tracking_error_wh` against the constrained power goal.
- `--priority mppt` reserves DC solar first. `--priority ac` prioritizes AC charging when both sources compete for limited headroom. Both use the same DC balance. This experiment does not import VRM settings or reproduce Victron's optimizer.
- `dispatch.cost_uah` includes imports, export credits and 1.19 UAH per discharged DC kWh. For `matched_cost_uah` each segment ends with a virtual top-up to the highest ending SOC among runs in that invocation. The estimate uses 95% charging efficiency and the segment's last buy price. It does not change energy totals or assume that actual charging was possible. Compare within one invocation and check unmet load separately.

On the synthetic example at 0.5%/s, 2 s delay, MPPT first and an 80% floor, Total peak export fell from 3,996 to 2,700 W and export from 17.57 to 7.73 Wh. Huawei yield fell by 130 Wh, MPPT supplied 96 Wh more and matched cost rose from 140.98 to 141.10 UAH. Per Phase had no material net export in either run. Final SOC was 83.67% against an 80% target. The example uses synthetic grid-connected inputs during the drop.

### Compare PV placement over the same captured intervals

```bash
python3 -IS tools/house_comparison.py day.jsonl.gz --trial-dir ./saved-trial \
  --soc-floor 80 --dess tools/house_schedule.json > placements.json
```

[house_comparison.py](../tools/house_comparison.py) runs 16 grid-only cases, combining AC-Out (1) and AC-In 2 (2), Total (1) and Per Phase (2), 0.5 and 5%/s, and recorded or zero MPPT. `--dess` adds 16 cases with a supplied UTC SOC schedule. The example is hypothetical. Recording the Dynamic ESS active flag does not capture its plan. Each segment starts with recorded SOC, fresh command state and a fresh setpoint. Inspect `input.compared_s`, `segments`, excluded time, and `observed_wh` before comparing simulated energy. Do not scale these fragments to a full day.

The separate [rolling replay](offline-checks.md#check-missed-exports-with-the-previous-meter-poll) in `rolling` uses the last distinct paired observation, current PV and the recorded placement. Compare it with `input.observed_wh` for the same intervals. It does not feed historical meter observations into the alternative dispatch policies.

The quick model uses synthetic five-second proposals, an assumed 90 s timer, a two-second inverter delay and a one-second AC setpoint delay after initialization. In grid-target cases it adds a 625 W import margin. AC-In 2 compensation uses the preceding PV observation. BMS bounds apply immediately. The MPPT comparison holds the battery charge ceiling fixed. Signed upstream residuals enter site accounting only. Compare `export_wh` with `export_without_residual_wh`. `phase_export_wh` sums outward flow on individual phases before netting. `curtailed_wh` includes ramp shortfalls relative to the captured PV trace. These simulations cannot establish the physical timer response or safe island operation.

### Replay a house window with stock hub4control

Use the verified beta22 runtime and offline container options from the [controller lab setup](venus-controller.md#test-with-the-victron-venus-os-390-controller). Mount only the saved input file and, if needed, a saved trial directory read-only. The example expects the verified runtime in `$lab/root` and a saved capture in `$PWD/day.jsonl.gz`.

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

### Controller ownership on the private bus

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

### Find and replay extreme Shadow events

Use a **completed local copy** of extended Shadow JSONL or multi-member gzip. The [scanner](../tools/shadow_events.py) needs only Python. The [automatic replay](../tests/integration/replay_shadow_events.py) scans the same file, then starts a fresh pinned beta22 controller for each selected window and mode. The example assumes the verified `$lab/root` above and a separate saved trial directory. Keep captures and reports outside the checkout.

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
