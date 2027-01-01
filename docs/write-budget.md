# Offline command budget for Huawei

The [budget](../tools/write_budget.py) runs only in the simulator. The driver never imports it. It has no Modbus or D-Bus client. The example budgets are experimental policy choices. They do not specify Huawei memory endurance or prove any behavior of register 42019.

## Reproduce the comparison

From the checkout, use Python 3.12 or later.

```bash
python3 -IS tools/simulate_write_budget.py --rate 1500
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario heat-pump
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario staircase --recovery-percent 0
python3 -IS tools/simulate_write_budget.py --scenario cloudy-pump --recovery-percent 25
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
- The optional restart experiment resets all three local controllers at the same virtual second. Each budget reloads its own counters, rolling timestamps and expected target against a simulated readback. Only the battery-aware checkpoint is kept at the requested path. Version 1 reloads with zero reserve. Version 2 records the reserve and its counters. An inconsistent target or clock stops the experiment. Prior observations and learned sequences are discarded. Increases are held for 30 seconds after restart. The optional external reference runs continuously.

## Battery-aware comparison

The `battery_aware` policy uses the same limiter and immediate cuts. Only fresh five-second requests can authorize increases. Two changes conserve slots even at `--recovery-percent 0`.

1. Skip a rise when available PV is already at or below the active cap. Count these decisions in `no_headroom`. Available PV is known to this synthetic model. Output alone cannot establish it on a curtailed device.
2. After two identical descending sequences, match the original level and the first two cuts again. A single tighter command can cover up to two more cuts if, at the modeled ramp, output would stay above the present request until the predicted cut. The model uses only past and current observations. It never delays a reduction. `grouped_cuts` counts these decisions. A gap clears the sequence. If the load unexpectedly rebounds, the tighter cap can cause extra discharge during the usual rise hold. A test at 200 W/s measured 3.055 Wh extra by the end of the hold.

The comparison also models a **separate, bounded allowance** for material discharge. The CLI example defaults to 50% additional attempts, or 180 per hour and 1,080 per day in total. The standalone `WriteBudget` and timed dongle have zero extra allowance by default. This parameter is a simulation choice.

- A rise beyond the original budget needs at least 1 kW of relief. Two readings exactly five seconds apart must show output settled at the same confirmed cap. Both requests, the simulated available PV and the measured discharge in the model must support the **whole** step. The normal 30-second rise hold, spacing and restart checks still apply.
- Both rolling windows count every attempt, including subsequent cuts and renewals. A recovery is denied when either enlarged window is full. Cuts and required renewals retain priority even then. `recoveries` counts the subset of `over_budget` that raised the cap. No rejected value is queued.
- `deferred` counts denied decisions. The original budget evaluates every second. The new policy evaluates rises only on a request, so use energy and actual writes for comparisons.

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
