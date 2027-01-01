# Offline command budget for Huawei

The [budget](../tools/write_budget.py) runs only in the simulator. The driver never imports it. It has no Modbus or D-Bus client. The example budgets are experimental policy choices. They do not specify Huawei memory endurance or prove any behavior of register 42019.

## Reproduce the comparison

From the checkout, use Python 3.12 or later.

```bash
python3 -IS tools/simulate_write_budget.py --rate 1500
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario heat-pump
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario staircase --recovery-percent 0
python3 -IS tools/simulate_write_budget.py --scenario cloudy-pump --recovery-percent 25
python3 -IS tools/simulate_write_budget.py --scenario staircase --rate 1500 --recovery-percent 50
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
- The optional restart experiment resets all four local controllers at the same virtual second. Each budget reloads its own counters, rolling timestamps and expected target against a simulated readback. Only the `battery_aware` checkpoint is kept at the requested path. Version 1 reloads with zero reserve. Version 2 records the reserve and its counters. An inconsistent target or clock stops the experiment. Prior observations, pending holds and learned sequences are discarded. Increases are held for 30 seconds after restart. The optional external reference runs continuously.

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

**Selection happens after the replay.** `optimized` contains the candidate only when discharge strictly decreases, exported energy and peak export power do not rise, total attempts and both rolling peaks do not rise, and no request is exceeded. The comparison uses integer watt-seconds before rounding. Otherwise it retains `battery_aware`. Inspect `selected_policy`, `rejected_by` and the raw `candidate` for ties or adverse results. This comparison cannot guarantee the same outcome on future loads or bound export at every second.

### When an early cut costs more than it saves

The previous rule allowed a fast cut whenever either enlarged window reached 75%. In the eight-hour staircase at 75% reserve, the first such cut came after 6 h 18 min 5 s. The day had used 946 of 1,260 attempts, but the hour had used only 149 of 210. With a 6 kW load the candidate went straight from 8.7 to 2.7 kW, skipping five seconds at 5.7 kW. At 1,500 W/s this cost 7,750 watt-seconds per occurrence. The 51 skipped steps added 109.792 Wh without enabling a single additional rise. The original selector rejected the candidate.

The simulator now checks two risks against allowances including reserve. Neither check changes write admission or uses the remaining replay duration.

1. **Sustained demand.** Above 75% hourly use, start conserving if the hour is full, the last ten minutes imply a rate above the hourly allowance, or at least half the daily allowance has been used. To avoid switching on and off as grouping saves writes, exit when the hourly count plus the last ten minutes of attempts falls to 75% or less of the hourly allowance. Ten minutes without attempts also clears this state.
2. **Imminent shortage.** At 75% or more in either window, check whether repeating the last 30 seconds of attempts would exceed either allowance by the next rise interval. Discount attempts expiring at or before that boundary only in the forecast. A tie leaves the original steps intact.

The revised candidate matches the baseline command trace for both the eight-hour run at 75% and the one-hour run at 50% that previously cost 6.458 Wh. A discharge tie still produces `rejected_by: ["discharge_ws"]` because selection requires a strict improvement.

### Results with a 1,500 W/s ramp

Values are writes / export kWh / battery discharge kWh. The mixed trace switches a 1.2 kW load on for 35 s and 85 s in each 180 s cycle above a 3.05 kW base, with 8 kW available PV.

| Load | Reserve | Battery-aware baseline | Candidate |
| --- | ---: | ---: | ---: |
| Staircase, 8 h | 0% | 737 / 0.191 / 48.641 | 732 / 0.183 / 41.784 |
| Staircase, 8 h | 25% | 915 / 0.243 / 40.208 | 905 / 0.229 / 32.922 |
| Staircase, 8 h | 50% | 1088 / 0.291 / 32.725 | 1068 / 0.277 / 28.044 |
| Staircase, 8 h | 75% | 1200 / 0.321 / 27.760 | 1200 / 0.321 / 27.760 |
| Staircase, 25 h | 50% | 1230 / 0.301 / 195.884 | 1230 / 0.294 / 190.353 |
| Mixed pulses, 25 h | 50% | 1161 / 0.002 / 14.540 | 1141 / 0.002 / 13.535 |

At 50% reserve the eight-hour staircase saved 4.681 kWh of discharge, 13.33 Wh of export and 20 writes against the baseline. Peak export stayed at 3.5 kW and the busiest hour remained at 150 attempts. The first early cut came after 3 h 36 min 5 s. Ending the run at four hours instead would cost 25.833 Wh for 12 saved attempts. The selector retains the baseline in that case.

Across six eight-hour traces at 150 and 1,500 W/s and four reserves (0%, 25%, 50%, 75%), three candidates improved and 45 tied. In twelve 25-hour runs at 50%, two improved and ten tied. Delaying conservation has a cost compared with the previous candidate. Discharge rose by 396.375 Wh in the eight-hour staircase at 25% and by 185.250 Wh in the 25-hour staircase at 50%. Both still improved on the battery-aware baseline.

Sweeping every integer reserve from 0% through 100% on the fast eight-hour staircase yielded 56 accepted improvements, 34 ties and 11 lower-discharge candidates rejected for more attempts or higher rolling peaks. None of those 101 candidates increased discharge. This result is specific to that trace and duration.

## How to interpret the numbers

Each case uses the same synthetic load and available PV for each policy. A five-second demand signal requests the total load less 50 W, floored at zero. The inverter starts unrestricted at 30 kW rating. The local limiter uses 300 W steps rounded down and a 30-second rise hold. The reference uses its own defaults, including upward rounding. Changes are acknowledged immediately. While limited, our policy models a renewal after 600 seconds. This is an assumption about the simulated command stream.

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
