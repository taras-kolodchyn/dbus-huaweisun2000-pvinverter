# Offline command budget for Huawei

The [budget](../tools/write_budget.py) runs only in the simulator. The driver never imports it. It has no Modbus or D-Bus client. The example budgets are experimental policy choices. They do not specify Huawei memory endurance or prove any behavior of register 42019.

## Reproduce the comparison

From the checkout, use Python 3.12 or later.

```bash
python3 -IS tools/simulate_write_budget.py --rate 1500
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario heat-pump
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario staircase --recovery-percent 0
python3 -IS tools/simulate_write_budget.py --scenario cloudy-pump --recovery-percent 25
python3 -IS tools/simulate_write_budget.py --scenario staircase --rate 1500 --recovery-percent 25
python3 -IS tools/simulate_write_budget.py --scenario staircase --rate 1500 --recovery-percent 50
python3 -IS tools/simulate_write_budget.py --scenario staircase --rate 1500 --recovery-percent 50 --seconds 90000
python3 -IS tools/simulate_write_budget.py --scenario staircase --rate 1500 --recovery-percent 75
python3 -IS tools/simulate_write_budget.py --scenario staircase --seconds 3600 --recovery-percent 50
python3 -IS tools/simulate_write_budget.py --scenario mixed-pulses --seconds 90000
work="$(mktemp -d)"
python3 -IS tools/simulate_write_budget.py --scenario heat-pump --seconds 7200 \
  --restart-at 3600 --checkpoint "$work/budget.json"
```

The optional external comparison uses the [kcbam decision module at f8480a6](https://github.com/kcbam/dbus-huaweisun2000-pvinverter/blob/f8480a673beb7daa1aa75a939e904311f98c74b7/power_limiter.py). Supply a separate local copy with `--reference /path/to/power_limiter.py`. The tool requires the exact reviewed SHA-256 digest before loading the standalone module. It never downloads files. No external driver or device client runs.

## Why discharge increased

The original `adaptive` policy can refuse every rise after a cut until an older command leaves a rolling window. The timer keeps renewing the last low limit. In the pump replay, the first refusal comes at 06:30 elapsed with 720 attempts in the day. The cap stays at 4.8 kW instead of returning to 13.8 kW. In the staircase replay, four cuts and a rise per cycle exhaust the hourly allowance first. At minute 49 a permitted 11.7 kW request leaves the cap at zero.

The comparison preserves `unbudgeted` and `adaptive` as controls. Read `extra_discharge_wh` on each budgeted run as its discharge minus the local unbudgeted run on the same trace. This includes the effects of command timing and the simulated AC ramp.

## Original rolling budget

- Use rolling intervals of one and 24 hours on the simulated clock. A write at the left boundary ages out. Defaults are 120 and 720 attempts. Override them with `--hourly` and `--daily`.
- Count all attempts, including cuts, timer renewals and attempts whose acknowledgement is lost. A reduction, including zero, always takes priority over budget. Renewals can also exceed either budget. The separate counters explain why a soft budget can be exceeded.
- Use the larger fraction consumed across the two windows. The minimum spacing before increases is 5 seconds below 50%, 15 seconds from 50% and 30 seconds from 75%. Exhaustion prevents increases until a slot returns. The next eligible decision uses the current target. A denied rise is never queued for later replay. Repeated identical values are suppressed except for required renewals.
- The timed Smart Dongle lab also accepts `TimedDongle(budget=WriteBudget(...))`. Its existing preflight, command grouping, confirmation, source and recovery checks remain in force. Accounting happens immediately before dispatch. Tests exercise lost acknowledgements and zero requests with an exhausted budget.
- The optional restart experiment resets all local controllers at the same virtual second. Each budget reloads its own counters, rolling timestamps and expected target against a simulated readback. Only the `battery_aware` checkpoint is kept at the requested path. Version 1 reloads with zero reserve. Version 2 records the reserve and its counters. An inconsistent target or clock stops the experiment. Prior observations, pending holds and learned sequences are discarded. Increases are held for 30 seconds after restart. The optional external reference runs continuously.

## Battery-aware comparison

The `battery_aware` policy uses the same limiter and immediate cuts. Only fresh five-second requests can authorize increases. Two changes conserve slots even at `--recovery-percent 0`.

1. Skip a rise when available PV is already at or below the active cap. Count these decisions in `no_headroom`. Available PV is known to this synthetic model. Output alone cannot establish it on a curtailed device.
2. After two identical descending sequences, match the original level and the first two cuts again. A single tighter command can cover up to two more cuts if, at the modeled ramp, output would stay above the present request until the predicted cut. The model uses only past and current observations. It never delays a reduction. `grouped_cuts` counts these decisions. A gap clears the sequence. If the load unexpectedly rebounds, the tighter cap can cause extra discharge during the usual rise hold. A test at 200 W/s measured 3.055 Wh extra by the end of the hold.

The comparison also models a **separate, bounded allowance** for material discharge. The CLI example defaults to 50% additional attempts, or 180 per hour and 1,080 per day in total. The standalone `WriteBudget` and timed dongle have zero extra allowance by default. This parameter is a simulation choice.

- A rise beyond the original budget needs at least 1 kW of relief. Two readings exactly five seconds apart must show output settled at the same confirmed cap. Both requests, the simulated available PV and the measured discharge in the model must support the **whole** step. The normal 30-second rise hold, spacing and restart checks still apply.
- Both rolling windows count every attempt, including subsequent cuts and renewals. A recovery is denied when either enlarged window is full. Cuts and required renewals retain priority even then. `recoveries` counts the subset of `over_budget` that raised the cap. No rejected value is queued.
- `deferred` counts denied decisions. The original budget evaluates every second. The new policy evaluates rises only on a request, so use energy and actual writes for comparisons.

## Using the same reserve more selectively

Compare `candidate` with `battery_aware` at the **same** hourly and daily budgets, reserve percentage, load, PV and ramp. The candidate makes decisions using current and past samples only. It retains the 30 s rise hold, the two-sample reserve checks and priority for cuts and renewals.

- Only under the pressure conditions below can a repeated falling sequence combine one more cut on a fast ramp. The same two earlier sequences and matching first two drops are required. The next level must remain positive after rounding. The additional reduction cannot exceed the previous drop, 3 kW or one five-second ramp interval. A wrong prediction can cost discharge until a fresh rise qualifies.
- Once a normal window fills, a rise of 1 kW to under 2 kW that needs reserve waits another 10 s for consistent evidence. This only applies if the model can reverse the step in one second. A gap, different target, changed cap or loss of support cancels the accumulated wait. The `reserve_holds` counter records held decisions. This can save attempts for sustained demand.

**Selection happens after the replay.** Start with `battery_aware` and compare `coarse` (300 W steps), `paired` (the policy from `3c5fbc1`) and `candidate` in turn against the current winner. Each comparison requires strictly lower discharge, no cap above a request and no increase in exported energy, export peaks, total attempts or either rolling write peak. Ties retain the earlier policy. Inspect `coarse_rejected_by`, `paired_rejected_by` and `rejected_by` for the three decisions. `selected_policy` identifies the complete run copied to `optimized`. The selector uses integer watt-seconds and cannot guarantee the same result on future loads.

### When an early cut costs more than it saves

The previous rule allowed a fast cut whenever either enlarged window reached 75%. In the eight-hour staircase at 75% reserve, the first such cut came after 6 h 18 min 5 s. The day had used 946 of 1,260 attempts, but the hour had used only 149 of 210. With a 6 kW load the candidate went straight from 8.7 to 2.7 kW, skipping five seconds at 5.7 kW. At 1,500 W/s this cost 7,750 watt-seconds per occurrence. The 51 skipped steps added 109.792 Wh without enabling a single additional rise. The original selector rejected the candidate.

The simulator estimates pressure using allowances including reserve. These checks leave admission unchanged and never use the remaining replay duration.

1. **Sustained demand.** Above 75% hourly use, start conserving if the hour is full, the last ten minutes imply a rate above the hourly allowance, or ten minutes at the hourly allowance would reach half the daily budget. The projection discounts expiring attempts. To avoid rapid switching, exit when the hourly count plus the last ten minutes of attempts falls to 75% or less of the hourly allowance. Ten minutes without attempts clears the state.
2. **Imminent shortage.** At 75% or more in either window, project the last 30 seconds of attempts onto the next rise interval. Combine cuts only if that traffic would exceed available slots and at least two slots remain for a cut and a rise. Expiry affects only the forecast.
3. **Recovery after overrun.** Mandatory commands can push the rolling day above its allowance. If either the current hour or the hour about to expire exceeded 75% hourly use, keep conserving for up to an hour after that pressure subsides, while daily use remains at least 75%. This avoids treating a forced pause as a quiet workload.

The revised candidate matches the baseline command trace for both the eight-hour run at 75% and the one-hour run at 50% that previously cost 6.458 Wh. A discharge tie still produces `rejected_by: ["discharge_ws"]` because selection requires a strict improvement.

### Sharing a limited number of rises across repeated cycles

Waiting longer to group cuts in `7879bdb` cost two rises in the 8 h staircase at 25% reserve and one in the 25 h run at 50%, compared with `03c8ffb`. The shorter run used 396.375 Wh more battery energy and the longer run used 185.250 Wh more.

At 25% reserve the ungrouped cycle needs 150 attempts per hour, exactly the enlarged allowance. After two identical cycles from zero back to zero, the candidate can cap a rise at the first observed lower level. The last two cycles must match in timing and watts, fit within ten minutes each, and show a high plateau followed by three or four cuts including zero. The ungrouped rate must reach the hourly allowance, with reserve enabled and at least 75% of the daily allowance still used after discounting attempts due to expire during a cycle.

The decision waits for the normal 30 s hold, a matching prefix and zero cap and output. Both ramps must settle in time. The first reduction is bounded by 3 kW. The candidate compares estimated battery relief per write through the first drop, including ramp losses. It chooses the smaller rise only on strict improvement. A mismatched request cancels the plan. A gap, insufficient PV, overlong cycle or restart clears the learned pattern. The normal limiter and admission checks still decide each command. `cycle_rises` counts dispatched increases to the smaller cap.

At 50% reserve the same 150 attempts per hour fit below the 180 allowance. The candidate instead groups cuts earlier under sustained pressure and accounts for the rolling window after an overrun.

### Recovering energy within a pair of cuts

In the 8 h staircase at 50% reserve, `145462f` started grouping at 3 h 24 min 5 s, twelve minutes earlier than `7879bdb`. Six additional groups saved six writes and 2 Wh of export. Each skipped 5.7 kW limit cost 7,750 watt-seconds of discharge. The total penalty was 46,500 watt-seconds, or 12.917 Wh.

The `paired` policy keeps the same command times. After two matching descents to zero, it tests the first cut and the grouped cut together at the modeled ramp. Both trajectories must settle within each five-second interval. The pair must reduce discharge, keep cumulative export at or below the coarse trajectory at every simulated second, and stay within the peak observed since startup or restart. The calculation uses the two past descents. The second command still requires a fresh matching drop, settled output, budget pressure and approval from the ordinary grouping rule. A gap or restart discards the pending pair. `paired_cuts` counts completed pairs.

For the 8 h case, the predicted low request is 2,950 W. Keeping a further 50 W margin leaves 200 W above the usual 2,700 W floor. The `paired` policy takes those 200 W off the first cut and adds them to the grouped cut, giving 8,500 W and 2,900 W. It holds the latter while the current request still supports that cap in the same 300 W interval. A 100 W deeper drop forced an extra cut in this policy.

| 8 h at 50% reserve | Discharge Wh | Export Wh | Writes | Peak export W |
| --- | ---: | ---: | ---: | ---: |
| Later grouping (`7879bdb`) | 28,044.028 | 277.333 | 1,068 | 3,500 |
| Earlier grouping (`coarse`) | 28,056.944 | 275.333 | 1,062 | 3,500 |
| Paired cuts (`paired`) | 28,041.611 | 275.333 | 1,062 | 3,500 |
| Lower final cap (`candidate`) | 27,974.819 | 251.333 | 1,062 | 3,500 |

The 138 paired cuts saved 15.333 Wh against `coarse`, but moved a one-second pulse. The surplus at 6 kW fell from 1,200 W to 1,000 W. At zero load it rose from 1,200 W to 1,400 W. The 3,500 W startup peak hid the change.

### Export when the load falls to zero

At 1,500 W/s the first second after a zero command still delivers 2,900 − 1,500 = 1,400 W. The candidate limits the final adjustment so that its residual cannot exceed the ordinary rounded cap's residual. Here the last positive cap returns to 2,700 W. The zero command still needs the actual request. The simulator tracks the largest surplus while demand is zero (`zero_load_peak_w`), energy exported in those seconds (`zero_load_export_ws`) and the largest surplus on any downward load transition (`load_drop_peak_w`). Both new peaks participate in selection.

To recover the lost energy, the candidate uses two matching cycles observed from zero to zero. Under budget pressure, a long, stable 12 kW load can support an 11,900 W cap after the usual 30 s hold and admission checks. The model then moves the existing 8,500 W cut one second earlier. It uses a temporary ceiling between observations, without synthesizing an ESS request. In this example the cap changes by 3,400 W and modeled AC output falls by 1,500 W before the next sample. The 3 kW bounds on the predicted load step and the one-second AC change apply separately from the cap change.

The forecast compares both trajectories second by second from the rise through shutdown. It requires positive net discharge savings, no cumulative discharge penalty at any intermediate point and no higher instantaneous export on the learned load. The plan requires ordinary daily capacity for a rise and four cuts. A cut cannot move across a reporting hour or raise the rolling hourly peak by using a slot before expiry. A changed request, missing evidence or restart cancels the forecast. At dispatch the output must have settled at the expected cap with sufficient simulated PV.

In the 8 h, 50% replay, 49 of the 1,062 commands moved one second earlier. The other 89 grouped descents used the lower final cap without advancing a command. No second of the 28,800-second trace had higher export than `paired`. Zero-load export fell from 87.667 to 80.000 Wh and both load-drop peaks fell from 1,400 to 1,200 W. Total export fell by 24 Wh and discharge by 66.792 Wh. The busiest hour still had 150 attempts.

**Forecast limitation.** A sudden drop five seconds earlier than predicted or a restart after the finer rise can leave the higher cap active at the first drop. Tests reproduced 1,400 W at that earlier edge. The selector rejected those runs on `load_drop_peak_w`. This check only compares completed simulations. A live controller cannot undo a pulse. At 4 h the candidate saved 18 writes but used 1.958 Wh more than `battery_aware`, so the selector kept the latter.

### Results with a 1,500 W/s ramp

Values are writes / export kWh / battery discharge kWh. The mixed trace switches a 1.2 kW load on for 35 s and 85 s in each 180 s cycle above a 3.05 kW base, with 8 kW available PV.

| Load | Reserve | Battery-aware baseline | Candidate |
| --- | ---: | ---: | ---: |
| Staircase, 8 h | 0% | 737 / 0.191 / 48.641 | 732 / 0.124 / 41.456 |
| Staircase, 8 h | 25% | 915 / 0.243 / 40.208 | 902 / 0.174 / 32.099 |
| Staircase, 8 h | 50% | 1088 / 0.291 / 32.725 | 1062 / 0.251 / 27.975 |
| Staircase, 8 h | 75% | 1200 / 0.321 / 27.760 | 1200 / 0.321 / 27.760 |
| Staircase, 25 h | 50% | 1230 / 0.301 / 195.884 | 1220 / 0.265 / 190.090 |
| Mixed pulses, 25 h | 50% | 1161 / 0.002 / 14.540 | 1141 / 0.002 / 13.535 |

Across 520 comparisons with `3c5fbc1`, the raw candidate reduced both load-drop peaks, export and discharge in 281 runs and tied in 239. All write counts, rolling peaks and full-run export peaks matched. After selection, 213 runs used less battery energy and 307 tied the previously selected policy. The sweeps overlap and the interrupted forecasts above are separate tests.

| Comparison set | Raw improvements | Raw ties |
| --- | ---: | ---: |
| Six traces at 150 and 1,500 W/s, 8 h at 0/25/50/75% and 25 h at 50% | 4 | 56 |
| Staircase, 1/8/25 h, 0–100% in 1% steps | 159 | 144 |
| Staircase, 8 h at 50%, 150–3,000 W/s in 50 W/s steps | 24 | 34 |
| Staircase, 8 h at 50%, hourly allowance 1–99, daily allowance six times hourly | 94 | 5 |

## How to interpret the numbers

Each case uses the same synthetic load and available PV for each policy. A five-second demand signal requests the total load less 50 W, floored at zero. The inverter starts unrestricted at 30 kW rating. Local policies round down in 300 W steps and hold rises for 30 seconds. The `paired` and `candidate` policies can refine reductions to whole watts. Only `candidate` can refine a plateau rise. That precision and the timing of the one-second advance have not been verified on hardware. The reference uses its own defaults, including upward rounding. Changes are acknowledged immediately. While limited, our policy models a renewal after 600 seconds. This is an assumption about the simulated command stream.

The one-second model limits the AC rate of change to `--rate` W/s in both directions. Available sun can fall immediately. Net surplus counts as export. The battery supplies up to 16 kW of residual demand above the 50 W grid target. The model assumes no charging headroom and unlimited discharge energy for scoring. It omits SOC evolution, DC solar, conversion losses, transport delays and device timer expiry. The imbalance case uses total phase power. This is a controller comparison under fixed inputs, not a forecast of actual battery use.

`cap_above_request_count` counts request ticks where the selected cap remained higher than requested, including rounding. It does not measure AC settling time. Use `writes`, `export_wh` and `discharge_wh` together.

### Eight-hour synthetic stress runs

Values in each cell are writes / export kWh / discharge kWh, rounded to three decimals. Each scenario repeats continuously for 28,800 seconds. The pump switches 9 kW every 65-second cycle. The staircase repeats a 9 → 6 → 3 → 0 kW drop followed by a return to 12 kW.

| Scenario | W/s | Local without budget | Local with budget | kcbam f8480a6 |
| --- | ---: | ---: | ---: | ---: |
| Heat pump | 150 | 887 / 1.810 / 47.878 | 729 / 1.479 / 48.310 | 887 / 2.472 / 46.185 |
| Heat pump | 1500 | 887 / 2.707 / 36.363 | 729 / 2.200 / 38.969 | 887 / 3.076 / 34.979 |
| Clouds | 150 | 48 / 0.009 / 32.382 | 48 / 0.009 / 32.382 | 48 / 0.009 / 32.382 |
| Clouds | 1500 | 48 / 0.001 / 17.779 | 48 / 0.001 / 17.779 | 48 / 0.001 / 16.854 |
| Imbalance | 150 | 48 / 0.001 / 2.159 | 48 / 0.001 / 2.159 | 48 / 0.001 / 0.000 |
| Imbalance | 1500 | 48 / 0.000 / 2.160 | 48 / 0.000 / 2.160 | 48 / 0.000 / 0.000 |
| Staircase | 150 | 1200 / 12.769 / 32.798 | 737 / 5.336 / 58.072 | 720 / 13.367 / 31.008 |
| Staircase | 1500 | 1200 / 0.321 / 27.760 | 737 / 0.191 / 48.641 | 720 / 4.601 / 26.677 |

In the 1500 W/s pump case, budgeting saved 158 writes and 0.507 kWh of export compared with the same local policy without a budget. It also increased simulated discharge by 2.606 kWh. The staircase exposes a larger discharge penalty. These results argue against applying the test budgets directly to an installation.

### Battery-aware results on the same eight hours

Each cell again shows writes / export kWh / discharge kWh. The cloudy pump follows the same load with PV reduced to 3.6 kW for the first ten minutes of every half hour.

| Scenario | W/s | Original budget | Battery-aware, 0% extra | Battery-aware, 50% extra |
| --- | ---: | ---: | ---: | ---: |
| Heat pump | 150 | 729 / 1.479 / 48.310 | 729 / 1.479 / 48.310 | 887 / 1.810 / 47.878 |
| Heat pump | 1500 | 729 / 2.200 / 38.969 | 729 / 2.200 / 38.969 | 887 / 2.707 / 36.363 |
| Cloudy pump | 150 | 729 / 0.938 / 52.235 | 613 / 1.155 / 51.951 | 613 / 1.155 / 51.951 |
| Cloudy pump | 1500 | 729 / 1.457 / 45.952 | 613 / 1.793 / 44.223 | 613 / 1.793 / 44.223 |
| Staircase | 150 | 737 / 5.336 / 58.072 | 722 / 12.716 / 33.099 | 728 / 12.735 / 32.970 |
| Staircase | 1500 | 737 / 0.191 / 48.641 | 737 / 0.191 / 48.641 | 1088 / 0.291 / 32.725 |

The steady-load cloud and imbalance cases stayed unchanged at both rates. The 50% comparison never exceeded the unbudgeted export in these traces, but export increased against the original budget. The slow staircase exported an additional 7.399 kWh. A lower discharge total alone is insufficient to select a policy.

At 1,500 W/s the pump already matches unbudgeted discharge with a 25% reserve, at the cost of all previous write savings. The staircase still uses 4.965 kWh extra at 50%. Its 1,088 attempts include eight mandatory commands beyond 1,080. At 75% the penalty disappears with all 1,200 writes restored. Even the 50% allowance eventually fills under longer stress. In 25 hours of continuous synthetic pump cycling at 1,500 W/s it left 26.152 kWh of additional discharge. The model has no finite SOC or overnight period.
