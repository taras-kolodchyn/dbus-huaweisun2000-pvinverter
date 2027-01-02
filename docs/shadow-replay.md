# Capture and replay Shadow Mode

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions) · [Enable Shadow Mode](shadow-mode.md)

## Capture and replay samples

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

## Extended capture and offline replay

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

## Capture quality and delayed response

Extended Shadow records include read-only timing fields under `/Diagnostics/Shadow/`. `PvStartTimestamp` estimates the start of the paired inverter read including retries. `MeterTimestamp` identifies the meter observation. `Victron/GxTimestamp` retains the fractional GX poll time across refreshes and `Victron/PairTimestamp` identifies the pair used by that evaluation. These are driver timestamps in Unix seconds. The devices can sample internally at different times. No extra Modbus reads are needed.

Grid calculations require a new PV and meter pair and a GX observation within a common three-second window. A repeated evaluation may retain the last decision without advancing a rise hold. Incomplete or inconsistent new timestamps invalidate a replay pair. Older recordings use meter time for the PV observation and the original GX time. They cannot recover missing fractions, poll starts or intervening decisions. Inspect `quality.stale_reasons` for expired, future, invalid, repeated or misaligned observations. Older stale records count as `unclassified`. The keys in `quality.limit_mismatch_reasons` give the recorded and replayed limiter reasons in that order.

See [Compare two saved days](offline-checks.md#compare-two-saved-days) for a before-and-after summary of replay agreement, generating time, timing and trial exclusions.

### Investigate grid export

Run [shadow_export.py](../tools/shadow_export.py) on a completed local recording. Supply the saved trial directory whenever a trial took control during the capture.

```bash
python3 -IS tools/shadow_export.py samples.jsonl.gz --trial-dir ./saved-trial > exports.json
```

The tool selects the nearest eligible GX reading for each distinct meter update on grid input 2. It rejects conflicts and meter/GX time differences over one second. Gaps, trial windows and invalid samples break continuity. `episodes` counts contiguous export runs and `above_episodes` counts runs where export exceeds measured Huawei power. A negative grid reading denotes export. Negative battery power denotes discharge. A negative sum of Quattro inputs denotes reverse flow at that boundary.

Signals can overlap. `load-drop` requires a fall of at least 200 W between adjacent observations. `delayed-response` also requires discharge and a recovery of at least 200 W in both grid and battery power at the next observation. These are diagnostic thresholds only. The signed residual is meter power minus summed Quattro inputs, plus Huawei generation for AC-In 2. Other loads, meter accuracy and asynchronous sampling all affect it. Concurrent battery discharge and MPPT generation alone cannot establish which source supplied an export.

### Check replay coverage and dynamics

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

### Daily Total and Per Phase comparison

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
