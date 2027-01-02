# Private D-Bus and Venus controller lab

[Technical guides](README.md)

Run from the repository root. These experiments use simulated equipment or saved data. Keep the lab isolated from real devices.

## Test `/Ac/PowerLimit` on a private D-Bus

The [test tool](../tools/simulate_dbus_power_limit.py) runs the driver's PV service with an in-memory inverter and a second D-Bus connection acting as ESS. Each run creates and stops its own private daemon. Only this simulation exports a writable `/Ac/PowerLimit`. The installed driver, including Shadow Mode, keeps the path absent as required by the [Victron PV inverter interface](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters) for devices without active control. There is no switch to enable it on a GX.

Run from the repository root with the Venus image already cached. The container has only loopback networking, no host D-Bus socket and a read-only checkout.

```bash
run_venus_test() {
  docker run --rm --pull=never --network none --read-only --tmpfs /tmp --tmpfs /run \
    -v "$PWD:/workspace:ro" -w /workspace --entrypoint python3 \
    victronenergy/venus-docker:latest@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
    -B "$@"
}
run_venus_test tools/simulate_dbus_power_limit.py
run_venus_test tools/simulate_dbus_power_limit.py --available-watts 14000 --gradient 5 \
  --ceiling-watts 11000 --request 1 9000 --request 6 9000
run_venus_test tools/simulate_dbus_power_limit.py --ceiling-watts 11000 --retained-limit
run_venus_test tests/integration/check_smart_dongle.py
run_venus_test tests/integration/check_venus_ess.py
run_venus_test -I tests/integration/check_history_lifecycle.py
run_venus_test -I tests/integration/check_service_cycles.py
run_venus_test -I tests/integration/check_bus_cycles.py
run_venus_test -I tests/integration/check_monitoring_stack.py
```

Each `--request SECOND WATTS` sends one `SetValue` call before that simulated second's poll. Second 0 is reserved for the initial sample. Supply at most one call per second. The default requests 9,000 W at seconds 1 and 6. The CSV comes from D-Bus reads on the client connection.

| Second | ESS request | Target | `/Ac/PowerLimit` | `/Ac/Power` | Event |
| ---: | ---: | ---: | ---: | ---: | --- |
| 1 | 9,000 W | 9,000 W | 30,000 W | 12,000 W | Request accepted |
| 2 | — | 9,000 W | 9,000 W | 11,850 W | First matching readback |
| 6 | 9,000 W | 9,000 W | 9,000 W | 11,250 W | Same value renews the deadline |
| 21 | — | 9,000 W | 9,000 W | 9,000 W | Modeled generation reaches the target |
| 63 | — | 30,000 W | 9,000 W | 9,000 W | Release requested 57 seconds after the last call |
| 64 | — | — | 30,000 W | 9,150 W | Confirmed before the deadline at 66 |

- The limit is one total in watts across three phases. `SetValue` returns 0 for an accepted request, including zero watts. Invalid values and requests without usable feedback return 2. A repeated valid value renews the deadline even if it equals the current reading.
- `GetValue` reports simulated readback. The path is invalid before the first sample, during outages and recovery, and after a confirmation failure. Read-only `/Diagnostics/PowerLimit/` paths expose `RequestWatts`, `TargetWatts`, `CommandWatts`, `ReadbackWatts` and `State`. Commands only affect the model in memory.
- The shared model assumes one-second readback, a 30-second hold on increases, a 10-second device timer and a default 0.5%/s power ramp. The second example falls back to the independent 11,000 W ceiling. The timer and ramp are assumptions. This check does not run the Venus 3.90 ESS controller or establish Huawei firmware behavior.
- With `--retained-limit` the model ignores timer expiry. The third example confirms 11,000 W at second 64. Adding `--release-margin 0` delays confirmation to second 67, one second late.

The [offline model configuration](../tools/ess_model_config.py) groups inverter settings in `PlantConfig`, command timing in `PlannerConfig` and recovery switches in `RecoveryPolicy`. Pass one immutable `ModelConfig` directly to `PowerLimitModel`. Existing callers may still pass individual keyword arguments. Mixing the two forms is rejected. Switches accept only Python booleans. The [policy matrix](../tests/test_ess_model_config.py) checks all 1,024 combinations of the ten recovery switches, including 70 valid combinations.

```python
from ess_model_config import ModelConfig, PlantConfig, RecoveryPolicy
from ess_power_model import PowerLimitModel

config = ModelConfig(
    plant=PlantConfig(gradient=5, response_delay=2),
    policy=RecoveryPolicy.checked(forecast=True),
)
model = PowerLimitModel(config)
```

The integration check covers D-Bus change signals, zero and repeated requests, invalid input, expiry, link loss, recovery and refusal. It also checks read-only Shadow Mode, capture and replay, GX language changes, the daily meter panel and slow polling. Expected warnings come from simulated polling failures.

The [history and lifecycle check](../tests/integration/check_history_lifecycle.py) runs real GLib timers with a synthetic bus and inverter in a temporary directory. It delays the writer by 0.1, 1, 5 and 60 seconds. During the longest delay it also stalls a PV read for 15 seconds and checks that the watchdog clears stale values before either operation finishes. Each scenario sends SIGTERM to the test process itself and compares the saved file with its mirror. The reported lag measures the excess delay of a separate 100 ms heartbeat.

The [service cycle check](../tests/integration/check_service_cycles.py) runs the watchdog before a queued reply and then exercises the driver entry point 1,000 times with real GLib and simulated devices. It checks publication, shutdown order, worker and timer cleanup, and open descriptor counts after warmup. Use `--cycles 5` for a short run.

The [monitoring stack check](../tests/integration/check_monitoring_stack.py) connects the real PyModbus client to a loopback register server. It drops a completion notification, holds a Modbus reply beyond the freshness window and injects an exception on the first offline publication. A private D-Bus client verifies that stale values clear and fresh measurements resume. The daemon stays up during this test. The service then restarts on a different loopback address with a corrupt primary history, restores the mirror and stops during an active read. The server requires a single connection per start and FC03 throughout. The PV service must keep `/Ac/PowerLimit` absent.

## Test with the Victron Venus OS 3.90 controller

The optional [controller check](../tests/integration/check_venus_controller.py) starts Victron's **hub4control 1.4.6** from the [candidate feed](https://updates.victronenergy.com/feeds/venus/candidate/packages/scarthgap/cortexa53/) on a disposable Unix D-Bus. The [pinned package list](../tests/integration/venus-3.90-beta22.sha256) pairs the AArch64 build with the Venus OS 3.90 beta22 version marker. This runs the controller binary with simulated settings, system, battery, grid meter, VE.Bus and PV hardware. It does not boot a Cerbo firmware image. The writable limit exists only in the lab. The test never imports GX settings or opens a Modbus connection.

Prepare an external directory on an ARM64 Linux Docker host or Apple Silicon with Docker Desktop and amd64 support. The Python test harness uses the cached amd64 Venus image, while the controller runs with its own AArch64 loader and libraries. Preparation needs Python 3.12+, bsdtar and zstd. Only the explicit `--download` step uses curl. Omit that flag to reuse verified IPKs in the cache. A rotating feed may no longer have the pinned files. Preparation fails on missing files or digest changes. No IPKs or executables belong in the repository.

```bash
lab=$(mktemp -d)
python3 -IBS tests/integration/prepare_venus_controller.py "$lab/cache" "$lab/root" --download
run_controller_lab() {
  docker run --rm --pull=never --platform linux/amd64 --network none \
    --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --read-only \
    --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
    -v "$lab/root:/venus:ro" --entrypoint python3 \
    victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
    -B "$@"
}
run_pv_controller() {
  run_controller_lab tests/integration/check_venus_controller.py "$@"
}
run_controller_lab -I tests/integration/check_monitoring_stack.py --controller
run_pv_controller --position 2 --monitor
run_pv_controller --position 2
run_pv_controller --zero
run_pv_controller --mode 1 --seconds 48
run_pv_controller --mode 2 --seconds 48
run_pv_controller --mode 2 --seconds 48 --gradient 5
```

The first command adds the pinned controller to the read-only monitoring stack. It checks the controller's process identity, observes it reading the PV service and checks that it sends no limit requests during the outage and recovery. The other commands run the controller model. Each command prints JSON on stdout and controller logs on stderr.

In the controller model, position 1 means AC-Out and position 2 means AC-In 2. The site starts with a full battery, a 30 kW inverter generating 12 kW, phase loads of 2/3/4 kW, and a 50 W grid import setpoint. The check verifies the process behind each D-Bus call and compares the first request to the driver's Shadow Mode calculation.

| Scenario | Observed behavior on the beta22 fixture |
| --- | --- |
| Monitoring only | No limit path and no limit calls, even with `PvPowerLimiterActive=1`. That flag alone cannot confirm inverter control. |
| Total, AC-Out and AC-In 2 | First request 8,950 W, equal to the sum of loads minus 50 W. |
| Per Phase, AC-Out | First request 5,950 W, equal to three times the smallest load minus 50 W. |
| Zero load | Repeated 0 W requests renewed the simulated lease. |
| Controller stopped | With hardware expiry disabled in the model, the planner confirmed the 30,000 W register after 58 virtual seconds from the last processed request. This measures register recovery, not AC output recovery. |

The controller sent Double values roughly every five seconds. Subsequent requests changed with feedback and could include fractional watts. The planner rounds down, holds increases for 30 s and reports the simulated readback separately from actual modeled output. Poll timing can change subsequent values. In one 48 s Per Phase run at 5%/s, the modeled PV reached 7,750 W. L1 exported 583 W while the three phases together imported 1,250 W. The fixture holds loads fixed without Quattro phase balancing. These results establish D-Bus interoperability for the test adapter only. They cannot validate zero export, Huawei firmware response, island operation or physical fallback.

### Close the loop with three simulated Quattros

Run these with the same shell function. Omit `--quattro` for the passive baseline. Add `--trace` to include one-second samples from startup through the last controller tick.

```bash
run_pv_controller --quattro --mode 1 --seconds 78 --gradient 5 --trace
run_pv_controller --quattro --mode 2 --seconds 78 --gradient 5 --trace
run_pv_controller --quattro --mode 2 --seconds 78 --gradient 0.5
run_pv_controller --quattro --monitor --position 2
```

The [three-phase model](../tools/quattro_balance.py) consumes the controller's three `/Hub4/Lx/AcPowerSetpoint` commands. Following [Victron's multiphase regulation model](https://www.victronenergy.com/media/pg/Energy_Storage_System/en/multiphase-regulation.html), Total splits the requested conversion equally. Per Phase tracks each AC input independently and can transfer energy between phases through the common DC bus. With upstream PV, the grid meter sees PV production separately from VE.Bus input. The lab publishes updated AC inputs, outputs, meter readings, battery power and SOC on the private bus and checks the final values by reading them back.

The model assumes one 8 kW inverter and 140 A charger per phase, 95% efficiency each way, a 51 V DC bus, a 76.8 kWh battery starting full, a fixed 0 A charge limit, 320 A discharge limit and 20% SOC floor. These are simulation inputs. Conversion follows a complete three-phase command on the next one-second update. The lab falls back to pass-through after five seconds without a complete command. Neither timing is a measured Quattro response.

In JSON, `quattro.commands` lists the first tick for each command and its three targets in watts. Positive `grid_w` means import, positive `converter_w` means DC to AC and negative `battery_w` means discharge. The `flows` totals integrate samples 1 through the requested duration, excluding the virtual fallback test. Compare `phase_export_wh` with `net_export_wh` to see simultaneous import and export. Check `battery_discharge_wh` and `loss_wh` alongside any reduction in export. The shared DC bus can transfer power with zero net battery current. This grid-connected model omits reactive power, VE.Bus firmware dynamics, island protection and frequency control.

Example beta22 AC-Out runs with the same 2/3/4 kW load and full battery. Power values are the sample at 78 s. Energy columns cover the entire 78 s, including the initial surplus.

| Regulation | PV ramp | PV (W) | Grid L1 / L2 / L3 (W) | Net export (Wh) | Battery discharge (Wh) |
| --- | ---: | ---: | ---: | ---: | ---: |
| Total | 0.5%/s | 8,570 | −857 / +143 / +1,143 | 12.92 | 1.26 |
| Per Phase | 0.5%/s | 5,839 | +200 / +225 / +226 | 12.75 | 30.01 |
| Total | 5%/s | 8,992 | −997 / +3 / +1,003 | 5.42 | 0.00 |
| Per Phase | 5%/s | 8,138 | +200 / +225 / +225 | 5.40 | 29.75 |

At 5%/s, Per Phase reduced the sum of individual phase exports from 25.06 Wh in Total to 5.48 Wh. Net export barely changed. Per Phase still exported on L1 during startup and drew energy from the battery while the PV limit recovered. The 50 W site setting and the controller's evolving phase targets are distinct. These samples capture a transient, so timing and final values can vary across runs.

### Compare fixed and adaptive PV limit increases

The [response guard](../tools/ess_feedback.py) runs only in the offline lab. The default remains a fixed 30 s delay. To compare policies with the stock controller, use the private `run_pv_controller` function above.

```bash
for hold in 3 5 10 15 30 adaptive; do
  run_pv_controller --quattro --position 2 --mode 2 --gradient 5 \
    --rise-hold "$hold" --seconds 78 --trace
done
```

Use position 1 for AC-Out, mode 1 for Total, gradient 0.5 for a slower ramp or 158 seconds for a longer observation. Compare runs with matching initial requests and timing. Controller scheduling can change the second request substantially. Check battery discharge, net export **and** individual phase exports over the same interval.

The adaptive experiment samples the modeled site before deciding on each tick. A higher limit needs a repeated ESS request, confirmed register, AC power at the limit, fresh grid and phase control data, unused simulated PV and sustained import margin. Invalid data, missing ticks, a change in topology or an ESS request gap over six seconds discard the accumulated evidence. Total uses net import. Per Phase uses three times the smallest signed phase import. The increase cannot exceed the ESS request, independent ceiling, available PV, observed margin above the site target or 2% of rating per step.

| Sustained discharge overlapping curtailed PV | Minimum observation |
| --- | ---: |
| At least 2,000 W | 3 s |
| At least 1,000 W | 5 s |
| At least 500 W | 10 s |
| At least 200 W | 15 s |
| Below 200 W | 30 s |

These thresholds are experimental. The controller must send a new request to raise the limit, so actual waits can be longer. Reductions bypass this delay. The lowest same-tick request wins in adaptive mode. Existing confirmation and watchdog rules still apply. In particular, the simulated 60 s device lease rejects a tighter request during pending readback and needs a retry. Expiry and recovery remain separate from normal increases.

`requests[].overlap` flags a request arriving before previous register or AC feedback settled. The trace also records the response at the following decision tick. `response.raises` lists the tick, observation window and new watt limit. `response.discharge_while_limited_wh` integrates the smaller of battery discharge and unused PV while AC output matches a confirmed limit. This is a diagnostic estimate. The simulation knows available sunlight exactly and assumes synchronous one-second measurements. Neither assumption has been validated on hardware. The experiment cannot guarantee zero export or protect an islanded system.

In one 78 s AC-In 2 Per Phase comparison at 5%/s, all six runs had the same second request (about 2,694 W). The shortest hold drew the least battery energy but exported more during recovery.

| Rise hold | Battery discharge (Wh) | Net export (Wh) | Sum of phase exports (Wh) |
| --- | ---: | ---: | ---: |
| 3 s | 51.99 | 4.913 | 5.395 |
| 5 s | 75.92 | 4.702 | 5.184 |
| 10 s | 89.92 | 4.597 | 5.079 |
| 15 s | 96.17 | 4.583 | 5.065 |
| 30 s | 101.86 | 4.583 | 5.065 |
| Adaptive | 81.36 | 4.583 | 5.065 |

In separate 158 s Per Phase comparisons, switching from 30 s to adaptive reduced battery discharge from 259.72 to 172.04 Wh on AC-In 2 and from 31.79 to 18.97 Wh on AC-Out. Net export was unchanged within each pair. AC-In 2 was still drawing 2.13 kW from the battery at the end. In a 78 s Total comparison, L1 export increased from 18.95 to 19.05 Wh despite identical net export. These are examples from the synthetic site, not settings for an installation.

### Compare AC-In 2 and AC-Out rise policies

Use `--rise-hold placement` with `--quattro` in the private controller lab. The planner picks the policy from the modeled PV position. This option only affects the offline experiment. The default remains 30 s.

```bash
for position in 1 2; do
  for hold in adaptive placement; do
    run_pv_controller --quattro --position "$position" --mode 2 --gradient 5 \
      --rise-hold "$hold" --seconds 158 --trace
  done
done
```

Both policies retain the adaptive checks above. The placement experiment also reconstructs the current flow from synchronous VE.Bus data and compares it with observed AC input, grid and battery power. Missing or inconsistent measurements clear the rise history. A change of active input restarts observation. The trace reports `placement_room_w` at a settled limit and `invalid-placement` for a failed consistency check.

| PV connection | Additional check before raising the limit | Observation window for a 30 kW model |
| --- | --- | --- |
| AC-In 2 (position 2) | Require input 2. Bound the step by both measured VE.Bus input and commanded input after subtracting PV and the grid target. Total uses their respective sums. Per Phase uses three times each minimum. | From 600 W of overlapping discharge, use 3 s and average the lowest pending and latest ESS requests to smooth alternating demands. The latest request caps every rise. Below 600 W use the adaptive schedule. |
| AC-Out (position 1) | Reconstruct downstream loads and preview the three converters sharing a DC bus with zero charge allowance. Reduce the proposed step until predicted import meets the selected Total or Per Phase target. | Use 3 s from 600 W, 5 s from 200 W and 30 s below 200 W. |

The paired 158 s Per Phase runs below used matching request times and identical first two requests within each pair. The first request arrived at 5 s. The site started at 12 kW PV with 2 / 3 / 4 kW loads. Values show adaptive → placement in Wh.

| Connection | Ramp | Battery discharge | Net export | Sum of phase exports |
| --- | ---: | ---: | ---: | ---: |
| AC-In 2 | 0.5%/s | 53.20 → 51.52 | 12.833 → 12.833 | 15.172 → 15.172 |
| AC-Out | 0.5%/s | 35.54 → 33.86 | 12.750 → 12.750 | 15.072 → 14.016 |
| AC-In 2 | 5%/s | 163.70 → 145.11 | 5.417 → 5.417 | 5.938 → 5.938 |
| AC-Out | 5%/s | 18.12 → 12.53 | 5.404 → 5.404 | 5.477 → 5.477 |

AC-In 2 still drew 0.83 kW from the battery at the end of the 5%/s run. In an earlier 5%/s comparison with the first request at 4 s, discharge fell from 172.04 to 157.10 Wh on AC-In 2 and from 18.97 to 12.99 Wh on AC-Out. These transients depend on request timing and the depth of the initial cut. Compare policies within a pair only.

In a separate 78 s AC-In 2 Total pair at 5%/s, discharge fell from 14.10 to 10.70 Wh while L1 export rose from 18.694 to 18.765 Wh. The aggregate export remained 4.583 Wh.

The prediction assumes unchanged loads and VE.Bus targets during the step. It cannot prevent startup export or anticipate a sudden load drop. With `--zero` and a 5%/s ramp, all four placement and regulation combinations exported 28.33 Wh before PV reached zero. The controller requested zero and the planner made no rises. These grid-connected simulations do not validate island operation or hardware protection.

### Dynamic loads, BMS limits and Huawei response

Use the same isolated controller lab with `--quattro` and either `placement` or `adaptive`. The [profiles](../tools/ess_site.py) change inputs at integer seconds. The PV service reports actual modeled AC power. A cloud immediately caps output, while a return of sunlight still respects the current PV limit and ramp.

```bash
run_pv_controller --scenario house --quattro --position 1 --mode 2 \
  --rise-hold placement --gradient 5 --response-delay 2 --seconds 158 --trace > house.json
run_pv_controller --scenario bms --quattro --position 2 --mode 1 \
  --rise-hold placement --gradient 0.5 --response-delay 2 --start-soc 85 \
  --priority mppt --seconds 78 --trace > bms.json
python3 -IS tools/ess_response.py --report house.json
python3 -IS tools/ess_response.py --calibrate
```

- **House** starts at 2 / 3 / 4 kW. A balanced 6 kW pump starts at 16 s and stops at 46 s. L1 adds 3 kW at 32 s. Available PV falls to 2 kW, rises to 14 kW, then drops to 1 kW and recovers. At 90 s the load falls from 12 to 3 kW. Charging and 4 kW of MPPT become available before charge permission drops to zero.
- **BMS** starts at 14 kW of PV and a 200 A charge limit. At 5 s charging stops. Later events exercise 160 A and 40 A limits, 4 kW of MPPT, loss of BMS communication from 45 through 53 s, reconnection and a temporary discharge prohibition. During BMS loss the model assumes pass-through, zero MPPT and no battery exchange. It rejects rises and discards phase commands until fresh feedback returns. This is a lab assumption, not verified firmware behavior.

Dynamic runs default to 85% SOC. Use `--start-soc` from 20 to 100. The one-second model limits energy by SOC headroom, BMS currents at 51 V and the existing 320 A discharge ceiling. With `--priority mppt`, DC solar gets first use of the DC demand and charging budget. With `--priority ac`, rectified AC gets first use. Remaining DC solar is curtailed. A change in DC limits or MPPT availability resets the rise history. Check `events` for actual starting PV, peak export, energy and seconds above 1 W of net export per interval. Compare runs with matching request timing and initial conditions.

The [response analyzer](../tools/ess_response.py) reads the trace independently of the injected delay and gradient. It separates acknowledgement, register confirmation, first AC movement and two consecutive samples within 10 W of the target. It uses interior increments for the ramp, excluding the first and last intervals. Settling time includes the step size and delay. Three or more consistent fits per direction earn `repeated`. Mixed fits withhold the aggregate rate. Superseded requests can have a provisional estimate excluded from the aggregate. A confirmed limit without measurable motion for 12 s is flagged as `no-response`. Missing samples, a moving baseline or changed sunlight invalidate the measurement.

`--calibrate` tests synthetic 9 kW steps in memory at 0.5, 1, 2 and 5%/s and a frozen AC response. These estimates are diagnostic only. The lab knows available sunlight and command timing. A read-only Shadow Mode capture alone cannot supply those inputs or verify an inverter's response.

In one set of 158 s house runs, the first ESS request arrived at 4 s. At 90 s the load fell from 12 to 3 kW. With a 5%/s ramp, a 2 s delay, 85% initial SOC and MPPT priority, the following 15 s included substantial export. The PV output at the event differed across runs because of earlier limit decisions.

| PV location | Regulation | Huawei at 90 s (kW) | Peak net export (kW) | Net export over 15 s (Wh) |
| --- | --- | ---: | ---: | ---: |
| AC-Out | Total | 9.663 | 6.663 | 19.44 |
| AC-Out | Per Phase | 7.326 | 4.326 | 12.17 |
| AC-In 2 | Total | 6.508 | 3.508 | 9.86 |
| AC-In 2 | Per Phase | 5.066 | 2.066 | 5.72 |

In the BMS runs at 14 kW PV and 9 kW load, battery charging fell from about 4.99 kW to zero at 5 s. Net export peaked at 5 kW. At 5%/s, export exceeded 1 W for 9–10 of the next 11 seconds. The 0.5%/s runs exported throughout the window. The first ESS request arrived a second earlier in the slower runs. These results describe grid-connected synthetic transients. They cannot establish safe island operation.
