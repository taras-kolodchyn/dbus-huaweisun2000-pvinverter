# Offline ESS simulation and calibration

[Technical guides](README.md) · [Private lab setup and shell helpers](venus-controller.md)

Run from the repository root. These experiments use simulated equipment or saved data. Keep the lab isolated from real devices.

The [offline write budget experiment](write-budget.md) measures the battery
discharge added by limiting Modbus commands. It compares unrestricted dispatch,
the original rolling budget and two battery-aware policies on the same inputs.
The offline comparison accepts a change only if discharge falls without
increasing export or write counts. Use `--recovery-percent 0` to isolate
savings at the original allowances.
It can also replay a pinned, separately supplied kcbam limiter.

## Simulate ESS power limits offline

Run the built-in 30 kW example from the repository root with Python 3.12 or later.

```bash
python3 tools/simulate_power_limit.py --step-watts 300
```

The simulator has no D-Bus or Modbus connection. The driver remains read-only toward the inverter and does not advertise `/Ac/PowerLimit`. The output describes proposed limits only. Actual inverter response, register expiry, write frequency and grid export require separate testing.

To replay your own events, save a CSV file such as `trace.csv` with strictly increasing whole seconds. An empty request is silence, a repeated value renews the request, and zero requests zero watts. An empty ceiling keeps the previous external limit.

```csv
second,request_watts,ceiling_watts
0,5401,
5,3000,
10,6500,
30,6500,
45,,5100
50,6500,
60,,9000
```

```bash
python3 tools/simulate_power_limit.py trace.csv --max-watts 30000 --step-watts 300 \
  --hold-seconds 30 --timeout-seconds 60 --fallback-watts 30000
```

The model rounds down to the configured step (default 1 W), applies reductions immediately and holds increases for 30 seconds by default. It returns to the simulated fallback after 60 seconds of silence at most, always respecting the external ceiling. In this example, the first request produces 5,400 W and the final fallback at second 110 is capped at 9,000 W. The CSV output includes each input event, intervening changes and expiry. `changed=1` marks a change in the proposed setpoint.

## Compare three-phase limits for Venus OS 3.90

The [Victron 3.90 beta notes](https://community.victronenergy.com/t/venus-os-v3-90-beta19-available-for-public-testing/63281) describe limiting PV based on the least loaded phase. This offline example assumes a full battery, no other sources and a symmetric three-phase inverter. It generates one total request in watts for the [PV inverter D-Bus interface](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters). The phase loads are synthetic inputs. The production driver and Smart Meter never participate.

```bash
python3 -I -S tools/simulate_venus_ess.py --regulation total
python3 -I -S tools/simulate_venus_ess.py --regulation per-phase --gradient 0.5
python3 -I -S tools/simulate_venus_ess.py --loads 3000 4000 5000 --gradient 5
python3 -I -S tools/simulate_venus_ess.py --scenario disconnect --ceiling-watts 11000
```

With 12 kW of available PV and the default 30 kW rating, the two example requests give these steady flows. Positive grid power means import.

| Regulation | Total request | L1 grid | L2 grid | L3 grid |
| --- | ---: | ---: | ---: | ---: |
| Total, sum of loads | 12 kW | −1 kW | 0 kW | +1 kW |
| Per phase, three times the smallest load | 9 kW | 0 kW | +1 kW | +2 kW |

Each CSV row samples the model **before** any proposed command that second. `request_watts` is the incoming ESS value, `target_watts` includes the independent ceiling and hold, and `command_watts` is blank unless the simulator proposes a change or renewal. `readback_watts` is the last observed limit. `model_limit_watts` and `model_power_watts` show the simulated inverter even during a link outage.

- `silence` (default) repeats the same ESS value every 5 seconds through second 20. Each repetition renews the 60-second ESS deadline. With the default 10-second device timer the last device renewal is at second 70. The planner proposes release at second 77 to allow up to three seconds for confirmation by second 80.
- `disconnect` removes feedback during seconds 21–35. The planner discards the old request and ignores the one at second 25. `late-disconnect` drops the link one second before the ESS deadline.
- `lost-ack` suppresses command acknowledgements while allowing readback. `refusal` leaves the device limit unchanged. The planner tolerates the previous reading for up to three seconds by default. An unrelated limit or a missed confirmation deadline blocks commands, including after a simulated restart.

### Dongle delays and recovery

```bash
python3 -I -S tools/simulate_venus_ess.py --ack-delay 0.4 --readback-delay 2 --response-delay 1.5
python3 -I -S tools/simulate_venus_ess.py --scenario lost-ack --confirmation-seconds 4
python3 -I -S tools/simulate_venus_ess.py --scenario reboot --retained-limit --ceiling-watts 11000
python3 -I -S tools/simulate_venus_ess.py --scenario hang --retained-limit
python3 -I -S tools/simulate_venus_ess.py --scenario conflict
```

All three delays are in seconds from the proposed command. `ack_elapsed_s` reports an acknowledgement at the next observable tick. Limit readback follows the configured delay, rounded up to at least the acknowledgement time. A separate delay precedes the linear power ramp. Renewing an unchanged limit keeps the ramp running. The defaults are a zero-second acknowledgement, one-second readback and zero ramp delay.

Choose the assumed duration of register 42019 with `--device-ttl` (10, 30, 60, 90 or 120 seconds). Use `--retained-limit` to model a device that keeps the cap until explicitly released. These options describe hypothetical behavior. They never set a register.

```bash
python3 -I -S tools/simulate_venus_ess.py --device-ttl 90 --scenario late-disconnect
python3 -I -S tools/simulate_venus_ess.py --device-ttl 60 --scenario late-disconnect --retained-limit
```

The ESS deadline stays at 60 seconds after the last accepted request. Shorter device timers can be renewed up to the last instant that still permits expiry at this deadline. With a longer timer the planner renews an unchanged cap only on a fresh request that would outlast the current timer. For a 60-second device timer, the planner rejects a tighter request during an outstanding change if applying it later would extend the device lease beyond the deadline. Retry after readback.

### Release timing and small changes

Both ESS tools reserve the confirmation window for release (default 3 s). With continuous feedback this can relax the cap up to 3 seconds early. A fresh request on the release tick takes priority. An earlier held increase must leave time for both confirmations. A command acknowledgement alone cannot confirm release. Use `--release-margin 0` to reproduce dispatch at the deadline and `--confirmation-seconds` to change the allowed feedback delay.

The CSV columns `deadline_second`, `confirmed_second` and `fallback_state` track the last accepted request. `pending` means the model is waiting for readback, `overdue` means the deadline has arrived without a matching reading, and `unknown` covers unavailable or untrusted feedback. `on-time` and `late` refer to verified readback of the independent ceiling. In the 90-second example above, one-second readback confirms release at 78, before the outage at 79–80. With `--readback-delay 3`, the outage hides confirmation. Two readings after reconnection verify recovery at 82, which is late. These are virtual timestamps, not a guarantee during a real outage.

For rapid decreases of up to 0.1% of rated power per sample (30 W at 30 kW), the planner can request a slightly lower limit to cover the following small steps. The default `--min-interval 3` allows up to 60 W extra reduction on a grouped request. A stable target can reclaim that headroom after the 30-second rise hold. A zero request, a larger drop, recovery or a required timer renewal bypasses grouping. The interval is a grouping window, not a hard limit on all traffic. With 60 consecutive requests from 9,000 to 8,941 W, the default 10 s device timer and 1 s feedback, the first minute contains 13 simulated commands including renewals. With `--min-interval 1` it contains 60.

An independent simulated watchdog takes over after three missed driver heartbeats in `hang`. In `reboot` the simulated GX is unavailable at seconds 21–35. The ESS simulation preserves an in-memory JSON record across planner replacement. A recovery record stays eligible for the longer of 60 seconds and the device timer plus 10 seconds since dispatch. This extra time only permits verification and rollback. An unexpected limit, invalid record or conflicting owner blocks new commands. A fresh ESS request is needed after recovery.

### Simulate a single timer trial and five-register recovery

```bash
python3 -I -S tools/simulate_timer_trial.py --device-ttl 90
python3 -I -S tools/simulate_timer_trial.py --device-ttl 90 --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario hang --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario reboot --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario restart --retained-limit
python3 -I -S tools/simulate_timer_trial.py --scenario conflict
```

This second simulation starts with a single 5,400 W cap at 6,000 W generation. There are no ESS renewals. The default `observe` scenario waits at least 120 simulated seconds and at least 30 seconds beyond the selected timer (default 90 s). JSON output separates the modeled device release time from recovery actions and final verified values.

A private temporary file holds the initial registers, target, timer and release attempts. In `reboot` the watchdog reloads this file after loss of all controller state. In `restart` it restarts after the first release, before confirmation. Each step needs two consecutive matching snapshots. The model restores 40126 first if still limited, then 42019 and 42014, and verifies all five registers including unchanged 40125 and 42017. A missing confirmation cannot trigger a duplicate attempt. In `conflict` a third party changes the cap during the outage and recovery stops. The temporary journal is removed when the simulation finishes.

Both simulations run offline. They install no watchdog on the GX. Matching numbers alone cannot establish ownership on real equipment. These models cannot validate grid protection, off-grid operation or behavior on a specific firmware.

### Analyze a local daylight trial

For a 90-second trial with up to three attempts, use the [whole-day evidence check and chart](offline-checks.md#check-the-90-second-trial). An individual attempt cannot establish whether earlier attempts were cleared to retry.

The analyzer detects the trial from files in a local copy. Keep captures from different runs in separate directories outside the repository.

```bash
python3 -I -S tools/analyze_ess_trial.py /path/to/timer-copy
```

For a single timer trial include `controller.log`, `summary.json`, `T.plan`, `T.result`, `T.restored`, `T.42014`, `T.42019` and `T.40126`. The analyzer compares the command record, timed power and limit samples, configuration reads and rollback events. It reports these results separately under `legs.T`.

- `timer_alignment` is `consistent`, `early`, `late`, `retained` or `inconclusive`. Two readings of the original limit after a confirmed reduction and before rollback support an unassisted return. `first_normal_interval_s` bounds that transition relative to dispatch. Timing alone cannot prove what caused the return.
- `cerbo_release` identifies an explicit watt-limit rollback. The before and after power medians provide context because available generation can change independently of the cap.
- `registers_restored` requires matching initial and final values, three logged checks and a completed recovery record. Check `issues` for inconsistent evidence. Missing readings, gaps longer than 6 s for power, 8 s for limits or 25 s for configuration, or a pending restoration prevent a positive timer verdict. Timer trials produce no calibration profile.

The `hypotheses` field compares four idealized 42019 clocks using only validated T observations. It assumes continuous polling, immediate register visibility at expiry and no competing writer. The observation window starts at dispatch. An accepted write can occur anywhere up to the acknowledgement. The analyzer bounds the longest possible gap from one read's start to the next read's completion and checks restoration independently.

| Evidence before rollback | Compatible models | Replay for a complete copy |
| --- | --- | --- |
| Return interval overlaps the expected expiry window | `write` | 6 cases |
| Reduced limit still observed past the latest expiry | `read`, `disconnect`, `retain` | 18 cases |
| Earlier or later return outside the window | None under these assumptions | All 24 for investigation |
| Incomplete log, pending restoration or excessive polling gap | No exclusion | No replay on analyzer errors |

Use `run_venus_test tools/simulate_dongle_timers.py --trial /copy` with a **synthetic or private offline copy** mounted read-only at `/copy` in the isolated container from the [private lab setup](venus-controller.md). Add `-v "$trial_copy:/copy:ro"` to the Docker invocation. The emulator uses the trial's timer and target in each of the six standard scenarios per selected model. It never replays device identifiers or real traffic. A model matching a trial cannot establish a hardware guarantee. An unchanged limit under polling leaves three different explanations.

**A/B gradient trials**

Use a copied directory containing `controller.log`, `summary.json` and the `.plan`, `.result` and `.restored` files for both A and B. The tools only read these files. Keep site data outside the repository.

```bash
python3 -I -S tools/analyze_ess_trial.py /path/to/copy
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg A
python3 -I -S tools/simulate_venus_ess.py --trial /path/to/copy --leg B --scenario disconnect --retained-limit
```

The analyzer expects the 30 kW trial with a 10% reduction, gradients of 0.5 and 5%/s and initial raw values `40125=1000`, `40126=30000`, `42014=0`, `42017=500`, `42019=0`. The JSON report checks each restoration record against its plan, checks the pairing window and compares the return to baseline. It reports the write acknowledgement, first matching limit read, first power drop of at least 3% of baseline and two consecutive samples within 1% of baseline around the target. Overlapping arrival intervals give an inconclusive comparison.

Check `issues` and `profiles` before using the results. Incomplete or inconsistent evidence prevents calibration. For each usable leg, the analyzer fits a delay at the configured slope using sample completion times. It skips profiles without an intermediate power measurement or with a root mean square error above the target tolerance. The simulator uses the measured acknowledgement, first limit read rounded up to whole seconds and fitted delay. These estimates include polling latency. The simulator keeps the synthetic loads, independent ceiling and confirmation window.

### Calibrate the offline Huawei model

Use [calibrate_huawei.py](../tools/calibrate_huawei.py) to estimate the delay and rate **independently** from one completed 30 kW daylight trial. Run it once per archived directory. It reads the same A/B or T files described above and prints a JSON report without device identifiers. The CSV simulator rechecks the original copy on each run. Neither command contacts the installation or changes the driver.

```bash
python3 -I -S tools/calibrate_huawei.py /path/to/copy
# A fitted reduction with an explicit assumption for an unmeasured recovery
python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/copy --leg A --recovery-gradient 0.5
# A timer trial with enough measurements in both directions
python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/timer-copy --leg T
```

Read `issues` first. A/B calibration additionally requires the full controller log with seven baseline readings per leg, matching setup, acknowledgement, timestamps, power samples, rollback and recovery. Failure in either leg blocks the pair. A timer trial without qualifying generation produces no model. An unsuccessful return to baseline prevents a power fit even if the timer outcome is clear.

| Evidence | Meaning |
| --- | --- |
| `acceptance_window_s`, `ack_s`, `first_limit_read_s` | Dispatch is time zero. An acknowledged request could have been accepted at any point up to the reply. The first matching register read includes polling latency. |
| `down.motion_window_s`, `down.arrival_window_s` | Read windows bracketing movement outside the initial tolerance and arrival within the target tolerance. A single jump can put both events in the same window. |
| `down.fit`, `up.fit` | Apparent delay, W/s and percent of rated power per second, or `null`. Three untimed post-rollback readings only confirm recovery. A T trial can supply a rising trace after confirmed release and before rollback. Its time origin is the earliest possible release, reported in `up.origin_s`. |
| `timer` | The T analyzer's compatible clock hypotheses and observed return interval. A/B alone cannot identify the timer. |

The [fit](../tools/huawei_ramp.py) allows each sample to occur anywhere between request and reply, with a tolerance of 1% of baseline power. It checks a flat baseline, linear transition and stable target against **all** those intervals. The reported bounds depend on this model and a stable solar input. An open upper speed bound is `null`. A point estimate requires at least three distinct intermediate levels spanning more than twice the tolerance, two final in-band readings and a feasible speed range within a factor of two and at most 100%/s. Midpoint regression selects a feasible rate and delay. Changes in irradiance and device caching can still affect the apparent response.

For sparse readings, use the following sensitivity check **only if** `down.nominal_delay_s` contains two bounds. Each run assumes the configured 42017 rate and one endpoint of the compatible delay interval. The example assumes 0.5%/s on recovery.

```bash
for bound in early late; do
    python3 -I -S tools/simulate_venus_ess.py --calibrate /path/to/copy --leg B \
        --nominal-bound "$bound" --recovery-gradient 0.5 > "B-$bound.csv"
done
```

The simulator logs assumptions to stderr. It rounds the first matching read up to a whole tick and applies the reduction delay once from dispatch. A missing recovery rate requires an explicit assumption. Recovery starts immediately in the simulation. Calibrated runs use the recorded timer duration for planning and assume the limit persists. Pass `--device-ttl` explicitly to explore assumed expiry. The existing `--trial` workflow is unchanged. These scenarios cannot establish physical protection or predict a different power range without further measurements.
