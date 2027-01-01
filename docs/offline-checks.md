# Offline checks for saved ESS data

Use local copies of extended version 1 Shadow JSONL or gzip files and the matching trial directories. Keep private captures and reports outside the checkout. The three tools read files and print their results to standard output. They do not open device connections, change the recorder or schedule trials.

## Calibrate the house model

```sh
python3 -IS tools/calibrate_house.py earlier.jsonl.gz --trial-dir earlier-trial
python3 -IS tools/calibrate_house.py earlier.jsonl.gz --trial-dir earlier-trial \
  --validate later.jsonl.gz --validation-trial-dir later-trial
```

With one recording the tool splits eligible time near 70% at a segment boundary. A single segment gives training data only. With two files it trains on the first and validates on the second, rejecting overlapping or reversed captures. Use the second method to check a model after developing it on the first day. Omit the corresponding trial option if the day had no trial. The recording alone cannot identify a takeover.

Start with `training_s`, `validated_s` and `unmatched_s`. Each group has one PV position, Hub4 mode and Dynamic ESS status. The active flag cannot reconstruct a VRM schedule. Gaps, trial windows, changes of group and setpoint changes break the converter history. The default simulated discharge floor is 20%. Use `--soc-floor` to test another assumption.

- The fit requires ten distinct GX and ten distinct paired meter observations. The phase medians in `upstream_w` are signed meter residuals after accounting for AC-In PV. Their positive parts are candidate loads. Sampling skew and meter errors also appear here. The margin is the median difference between estimated site exchange at the Quattros and the grid target, excluding the upstream residual.
- `delay_s` compares 0–6 s lags between net demand steps of at least 200 W and observed converter response. It needs at least five steps, a median relative error below 50% and a lead above ten percentage points over the next candidate. `eta` fits a common AC/DC efficiency on a 0.005 grid from 0.80 to 1.00, using at least ten GX samples with at least 300 W of net converter flow. Boundary optima are unresolved. Both are apparent parameters affected by telemetry cadence and unmeasured DC loads. A null fit retains the original one-tick setpoint rule or 95% efficiency respectively.
- Each replay starts with recorded SOC per segment and uses recorded load, PV, MPPT and charge constraints. The lag applies to requested converter power only. The baseline uses a 625 W margin and zero upstream residual. The fitted case uses training estimates. The guarded case reverts to baseline outside the training SOC range, clearing delayed requests while preserving battery energy. These independent cases never receive measured validation grid or battery power as prediction inputs.
- Compare grid and battery mean absolute error in watts **and** the four energy totals in Wh. `guarded_improved` covers only the two mean errors. Read `warnings` for worse energy estimates and missed export. `missed_export_wh` counts measured export during seconds modeled as import or zero. Figures describe only the retained intervals. No fitted settings are applied to the driver.

### Check missed exports with the previous meter poll

Compare `validation.guarded` with `validation.rolling` over the same eligible seconds. The former models a policy targeting site import. On AC-In 2 it adds the preceding Huawei output to the VE.Bus input target. With stable PV this largely cancels PV at the modeled grid meter. A fixed positive margin can mask real export when the Quattros draw very little at their own input and upstream loads change.

The rolling calculation replays the **recorded placement** one meter poll at a time. It uses the preceding aligned VE.Bus inputs as held targets and estimates the signed upstream residual from the same prior poll. For AC-In 2 the accounting is

~~~
prior residual = prior meter − prior VE.Bus input + prior Huawei PV
modeled meter = modeled VE.Bus input − current Huawei PV + prior residual
~~~

On AC-Out the VE.Bus output already includes PV, so both explicit PV terms drop out. The three simulated Quattros still enforce current load, MPPT, phase, battery and SOC constraints. If no constraint binds on AC-In 2, the formula simplifies to the previous grid reading adjusted for the change in PV. A sudden unobserved change in upstream load can still be missed. The calculation uses current PV and prior meter history, so it cannot predict a whole day ahead or validate a different connection.

The earlier observation must have been available before the current pair, with both source epochs advancing by at most 12 seconds and a newer GX observation. Only previous readings aligned within three seconds qualify. References stay fixed through repeated rows of the same poll. An aligned warm-up poll may seed the next estimate without adding any scored time. A negative downstream phase still excludes a load interval. A lost source, capture gap, trial, changed topology, ESS mode, BatteryLife state or target clears the reference.

- Check `reference_s`, `reference_pairs` and `fallback_s`. With no reference the calibration report uses the guarded model and the placement report uses the baseline. `persistence` holds the previous meter reading without PV adjustment and shares the same fallback.
- `export_pairs` counts distinct paired observations. `export_s` includes repeated seconds. `missed_export_s` counts export scored as zero or import. `false_export_s` counts the converse. The corresponding pair counts include any affected tick.
- `matched_export_wh` integrates the smaller outward power at each tick. `absolute_export_error_wh` integrates absolute differences in outward power before overestimates and underestimates can cancel. The top-level validation warnings still refer to the independent guarded case.

## Check the 90-second trial

```sh
python3 -IS tools/analyze_timer_day.py saved-trial > trial.json
python3 -IS tools/analyze_timer_day.py saved-trial --html > trial.html
```

Supply the parent directory containing the original `controller.log`, `summary.json` and all `attempt-1` through `attempt-3` subdirectories that were created. Preserve every marker, including `closed.json` and `T.retry`. Inspect `issues` first. The tool checks the ordered logs, stable generation, one cap intent and command at most, restart of monitoring, recovery evidence and the 65 s retry interval. A preflight skip can precede any setup. A sunlight change after setup requires verified original values, matching recovery receipts and no cap intent. A broken chain prevents a positive timer result.

The chart aligns PV, 40126 readbacks and commands to the estimated dispatch time. `first_normal_interval_s` brackets release between the last reduced read's start and the first normal read's completion. `consistent` means the bracket is compatible with the timer. `cerbo_release` identifies a verified fallback write. A skipped trial or restored settings alone cannot establish timer expiry or behavior on communication loss. Standalone older trials can still supply single-run evidence.

`limit_block_ms` summarizes timed 40125–40127 reads in the multi-attempt format. The timestamp for the settings check also includes other reads, so `settings_block_ms` stays null. The analyzer cannot infer missing timings.

## Compare two saved days

```sh
python3 -IS tools/compare_shadow_days.py earlier.jsonl.gz later.jsonl.gz \
  --previous-trial-dir earlier-trial --current-trial-dir later-trial
```

Each side excludes its own logged takeovers and cached observations touching them. The trial summary counts excluded rows, cached rows and bus outages separately. Activity groups use positive PV power versus idle as a proxy for daylight. Timing reports sample age and update intervals. `precision.span_s` uses the first observed PV start, meter and GX times for each new pair. Reuse and changes under the same timestamps are counted separately. Legacy recordings cannot supply the missing timestamps.

`match_pct` compares target, limit and reduction together on comparable rows. `coverage_pct` measures the share of contiguous generating time with comparable decisions at both ends in the same context. A capture gap over five seconds breaks continuity. Inspect the absolute durations and unknown rows alongside percentages. Deltas are later minus earlier. Count differences stay null if either file has no comparable rows.

The following are local analysis criteria. They do not enable inverter control.

- `insufficient-data` applies unless the files are chronological, disjoint, each within five seconds of 24 hours, with at least 95% of the nominal one-second rows, at most 1% of the span in gaps and at least 300 comparable generating seconds. An open trial or fewer than ten precise pairs in the later capture also blocks a comparison.
- `pass` requires at least 99.9% agreement, zero limit and reduction mismatches, no unclassified stale rows, no loss of generating coverage and no increase in gaps or unknown rows. The later active pairs must have complete clocks, consistent data, at most three seconds of spread and no limit increases on reused pairs.
- `review` identifies a complete comparison with a failed check. Look at `quality.limit_mismatch_reasons`, `quality.max_error_w` and `quality.stale_reasons` before interpreting the differences.
