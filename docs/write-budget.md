# Offline command budget for Huawei

The [budget](../tools/write_budget.py) runs only in the simulator. The driver never imports it. It has no Modbus or D-Bus client. The example budgets are experimental policy choices. They do not specify Huawei memory endurance or prove any behavior of register 42019.

## Reproduce the comparison

From the checkout, use Python 3.12 or later.

```bash
python3 -IS tools/simulate_write_budget.py --rate 1500
python3 -IS tools/simulate_write_budget.py --rate 150 --scenario heat-pump
work="$(mktemp -d)"
python3 -IS tools/simulate_write_budget.py --scenario heat-pump --seconds 7200 \
  --restart-at 3600 --checkpoint "$work/budget.json"
```

The optional third policy uses the [kcbam decision module at f8480a6](https://github.com/kcbam/dbus-huaweisun2000-pvinverter/blob/f8480a673beb7daa1aa75a939e904311f98c74b7/power_limiter.py). Supply a separate local copy with `--reference /path/to/power_limiter.py`. The tool requires the exact reviewed SHA-256 digest before loading the standalone module. It never downloads files. No external driver or device client runs.

## Policy

- Use rolling intervals of one and 24 hours on the simulated clock. A write at the left boundary ages out. Defaults are 120 and 720 attempts. Override them with `--hourly` and `--daily`.
- Count all attempts, including cuts, timer renewals and attempts whose acknowledgement is lost. A reduction, including zero, always takes priority over budget. Renewals can also exceed either budget. The separate counters explain why a soft budget can be exceeded.
- Use the larger fraction consumed across the two windows. The minimum spacing before increases is 5 seconds below 50%, 15 seconds from 50% and 30 seconds from 75%. Exhaustion prevents increases until a slot returns. The next eligible decision uses the current target. A denied rise is never queued for later replay. Repeated identical values are suppressed except for required renewals.
- The timed Smart Dongle lab also accepts `TimedDongle(budget=WriteBudget(...))`. Its existing preflight, command grouping, confirmation, source and recovery checks remain in force. Accounting happens immediately before dispatch. Tests exercise lost acknowledgements and zero requests with an exhausted budget.
- The optional restart experiment writes an atomic JSON checkpoint outside the checkout at a selected virtual second. It reloads the counters, rolling timestamps and expected target against a simulated readback. An inconsistent target or clock stops the experiment. Increases are held for 30 seconds after restart. A real Cerbo reboot is outside this experiment.

## How to interpret the numbers

Each case uses the same synthetic load and available PV for each policy. A five-second demand signal requests the total load less 50 W, floored at zero. The inverter starts unrestricted at 30 kW rating. The local limiter uses 300 W steps rounded down and a 30-second rise hold. The reference uses its own defaults, including upward rounding. Changes are acknowledged immediately. While limited, our policy models a renewal after 600 seconds. This is an assumption about the simulated command stream.

The one-second model limits the AC rate of change to `--rate` W/s in both directions. Available sun can fall immediately. Net surplus counts as export. The battery supplies up to 16 kW of residual demand above the 50 W grid target. The model assumes no charging headroom and unlimited discharge energy for scoring. It omits SOC evolution, DC solar, conversion losses, transport delays and device timer expiry. The imbalance case uses total phase power. This is a controller comparison under fixed inputs, not a forecast of actual battery use.

`cap_above_request_count` counts request ticks where the selected cap remained higher than requested, including rounding. It does not measure AC settling time. `deferred` counts blocked decisions, including repeat ticks. `over_budget` counts permitted attempts after exhaustion. Use `writes`, `export_wh` and `discharge_wh` together.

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
