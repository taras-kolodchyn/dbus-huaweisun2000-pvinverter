# Huawei ESS timing lab for Venus OS 3.90

The [private controller test](../tests/integration/check_timed_ess.py) runs the pinned Victron hub4control 1.4.6 binary with a synthetic grid, three Quattros and a 30 kW SUN2000. Only this laboratory exports a writable limit. All FC03 and FC16 frames go to a paired loopback emulator. There is no device address option. The installed driver, Smart Meter, Shadow capture and timer trial remain independent.

## Reproduce the experiments

Run from the repository root. The paired request sweep uses virtual time and no sockets.

```bash
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 0.5
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5 --block-overhead-ms 50
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5 --block-overhead-ms 100
python3 -IS tools/compare_ess_polling.py --staircase --gradient 5
python3 -IS tools/compare_ess_polling.py --staircase --gradient 0.5
```

For real-time controller runs use the [existing isolated Venus setup](venus-controller.md#test-with-the-victron-venus-os-390-controller). The commands below assume the verified package tree is already present at `$lab/root`.

```bash
run_timed_ess() {
  docker run --rm --pull=never --platform linux/amd64 --network none \
    --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges --read-only \
    --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
    -v "$lab/root:/venus:ro" --entrypoint python3 \
    victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
    -B tests/integration/check_timed_ess.py "$@"
}
for position in 1 2; do
  for policy in fixed-1s fixed-5s adaptive adaptive-blocks; do
    run_timed_ess --position "$position" --mode 1 --policy "$policy"
  done
  run_timed_ess --position "$position" --mode 2 --seconds 36
  run_timed_ess --position "$position" --case lost-ack --seconds 36 --trace
done
for fault in cloud-at-limit rating-changed gradient-changed; do
  run_timed_ess --case "$fault" --seconds 20
done
run_timed_ess --position 2 --case lost-ack --seconds 22 --ramp-mode continue
run_timed_ess --position 2 --case lost-ack --seconds 36 --ramp-mode continue
```

`--trace` adds incoming controller requests, per-second site samples and millisecond frame events. The wire clock starts two seconds before the first site sample for inventory. D-Bus requests are considered at the next site tick. The lab checks the sender PID on the private bus. Grid and battery measurements use modeled AC output even during a Huawei outage. The PV service only receives fresh decoded telemetry. The simulation separates register visibility, AC response and measurement age.

## Timing and recovery rules

- One exchange can be in flight. A tighter request takes precedence over a simultaneous poll. A queued rebound cannot replace a cut. A frame already sent can take effect after contact is lost.
- The adaptive intervals for a 40126 and 32080 read pair are 30 s during explicit unrestricted night, 5 s unrestricted by day, 1 s under a limit and 0.5 s for 6 s after a grid power drop of at least 3 kW. The grid signal is a proxy for a load change. A reply above 500 ms or a disconnect slows busy polling to 2 s for 10 s. The fixed baselines request pairs every 1 or 5 s. No policy builds a backlog of missed polls.
- A write acknowledgement reserves a verification read after 1 s. The deadline is 3 s **from dispatch**. No other command can pass verification. A stale PV sample over 6 s old blocks new requests. After 60 s without a fresh accepted request the timed experiment stops issuing commands. It assumes the last limit persists. It does not test automatic release, island operation or generator protection.
- A full inventory checks identity, rating (30075), gradient (42017), percentage (40125), scheduling (42014) and timer (42019). The lab expects 30 kW and the selected raw gradient of 500 or 5000. Read all six on startup, reconnect, before accepting recovery and before every subsequent cut in cuts-only mode. Single-register policies stagger the six reads at nominal 2.5 s intervals. Transport delays and verification can extend the sweep. A mismatch latches a stop and identifies the field in `config_drift`. The checks cannot exclude a competing change between reads.
- On a missing acknowledgement or verification timeout, discard queued requests and reconnect after 2 s. Ignore old-session replies. Never retry the uncertain command. A [reconciled cut](../tools/ess_reconciliation.py) permits **fresh, tighter requests only**. A rise cannot qualify. The observation window ends 100 s from original dispatch.
- `writes` counts dispatches, `confirmed` counts timely register confirmations and `recovery` records the later reconciliation outcome. A matched recovery never retroactively increments `confirmed`. `reversals` counts direction changes of dispatched limits. `first_dispatch_after_drop_ms` measures the next dispatch before load returns. It does not measure AC settling.

### Adaptive block reads

The timed lab defaults to `adaptive-blocks`. Select `--policy adaptive` in the controller experiment to reproduce the single-register baseline. Both use the same telemetry intervals, one in-flight request, urgent priority, 6 s PV age limit and 3 s command deadline. The first inventory and PV sample take five exchanges instead of eight. Identity, rating and PV power stay separate.

| FC03 start | Words | Data checked |
|---|---:|---|
| 40125 | 3 | Percentage and 32-bit watt limit. Check both on each regular poll, during recovery and before a fresh cuts-only command. |
| 42014 | 7 | Scheduling, active gradient and timer. Skip the two words of reactive gradient at 42015–42016 when interpreting the block. |

Each valid limit block refreshes the percentage check. A separate 40125 poll remains due on a quiet link, including at night. After the initial stagger, the scheduler requests each configuration group again after 12.5 s, measured from dispatch of its last successful read. This leaves 2.5 s for contention. At 15 s of age, missing or overdue configuration blocks new commands until fresh validated data arrives. Reconnecting discards all previous audit timestamps.

Verification still reads 40126 alone, one second after acknowledgement. Neither a routine block nor a cached value can confirm the command. A rejected, incomplete or malformed block stops the session. A timeout follows the existing disconnect and recovery path. The emulator permits only these two combined FC03 ranges. FC16 remains restricted to the original single-register operations. The physical dongle's support for both ranges and their timing are unknown.

### Coincident clouds and independent observations

The controller fixture reconstructs PV from separate house loads and VE.Bus output on AC-Out, or from the difference between VE.Bus input and grid metering on AC-In 2. It assumes an independent clear-sky reference reporting at least 11.5 kW, even during the local cloud fault. Both channels are synthetic. The standalone wire sweep supplies neither. A site without reliable independent evidence must stay blocked after an ambiguous command.

The lab requires continuous site samples from dispatch, at most 1.5 s apart, with a solar lower bound more than 50 W above the target. It checks direction, the configured rate plus 50 W tolerance and at least one intermediate AC reading. A skipped descent, implausible jump or lack of solar headroom withholds recovery. These thresholds are experimental.

Two matching 40126 reads must accompany AC readings within 10 W below the target, 1–3 s apart, corroborated by distinct site samples within 10 W of the target. Repeat the full inventory and confirm another matching pair before unlocking. An ambiguous plateau leaves the limit unavailable (`ambiguous-response`, then `ac-unverified` at timeout). `evidence_issue` reports the missing or inconsistent input. A cloud that mimics the complete trajectory while an independent estimate also fails can still be indistinguishable from a real cut.

### Repeated reductions

The timing lab keeps the lowest queued reduction within 150 W of the last dispatched limit for up to 6 s **from that dispatch**. Heartbeats cannot move the deadline. A zero request, a larger cumulative cut, a load-drop signal or cuts-only recovery bypasses grouping. Mandatory verification and any exchange already in progress still apply. Use `--group-ms 0` to disable grouping. A small change may take longer to reach the register with grouping.

`--ramp-mode restart` starts a new response delay on each changed cap. `continue` preserves the previous start time when tightening a cap that AC output is still approaching. Once the prior target has settled, either model starts a new delay. These are competing hypotheses about Huawei firmware.

The staircase starts at 12 kW and requests 9,000, 8,950, 8,900 and 8,850 W at 0, 2, 4 and 6 s. The channel has 200 ms RTT and the plant has 2 s delay. The table reports the first simulated AC sample at 8,850 W on a 100 ms grid. All eight runs read back 8,850 W at 8 s.

| Configured rate | Delay model | Four commands | Two grouped commands |
|---|---|---:|---:|
| 5%/s | Restart | 10.2 s | 8.2 s |
| 5%/s | Continue | 8.2 s | 8.2 s |
| 0.5%/s | Restart | 29.1 s | 25.1 s |
| 0.5%/s | Continue | 23.1 s | 23.1 s |

## Paired virtual-time sweep

Each 240 s trace includes 60 s of night, 90 s of daylight and five-second requests for 9 kW, zero and 10.5 kW starting at seconds 150, 165 and 185. Each seed adds the same 0–4,999 ms phase offset to all three transitions across policies. The [synthetic RTT distribution](smart-dongle.md#smart-dongle-latency-and-emergency-priority) is shared by request type and occurrence. Each row uses 1,000 seeds. Busy time includes inventory and verification.

| Ramp | Polling | Median requests | Median channel busy | Zero verified within 3 s | Within 20 s | Median to verify |
|---|---|---:|---:|---:|---:|---:|
| Both | 1 s | 325 | 75.31% | 385 | 708 | 2,774 ms |
| Both | 5 s | 189 | 44.27% | 532 | 733 | 1,724 ms |
| Both | Adaptive | 200 | 46.31% | 458 | 720 | 2,135 ms |
| Both | Adaptive blocks | 175 | 40.27% | 491 | 737 | 2,055 ms |
| 5%/s | Blocks + 50 ms | 175 | 41.53% | 486 | 738 | 2,072 ms |
| 5%/s | Blocks + 100 ms | 174 | 42.75% | 489 | 738 | 2,067 ms |

The sweep measures from the first zero request. The median includes only confirmed results before the rebound. Missing confirmations remain in the denominator for both counts. These synthetic latencies favor leaving the link free for commands. No interval guarantees zero export.

The 0.5%/s and 5%/s runs produced the same register counts. The trace has no independent site measurements to corroborate an ambiguous AC response. The combined reads reuse the latency draws for the limit, recheck and gradient reads they replace. The two slower scenarios add a fixed cost to every combined read. Changing timing can also change which requests time out.

With no extra block cost, median requests fell 12.5% and median reconnects fell from six to five. Under `paired_vs_adaptive`, 986 seeds used less channel time and 14 used more. Of 1,000 seeds, 156 gained a zero confirmation within 3 s and 123 lost one. The net gain of 33 does not guarantee a faster response on an individual trace.

At a fixed 200 ms round trip, requests fell from 325 to 292 over four minutes. Both adaptive policies took 111 PV samples and confirmed all three commands with dedicated reads.

## Controller runs with adaptive blocks

Eight isolated Total mode runs used the pinned Venus OS 3.90 beta22 controller, a 5%/s gradient and loopback Modbus. Use `--policy adaptive-blocks --seconds 36` at both positions for the first two rows and the fault commands above for the rest. The controller and D-Bus run in real time, so dispatches near the end of a run can vary by one tick.

| Scenario | Position | Time | Exchanges sent | Result |
|---|---|---:|---:|---|
| Fixed RTT | AC-Out | 36 s | 86 | 4/4 commands verified |
| Fixed RTT | AC-In 2 | 36 s | 82 | 5/5 commands verified |
| Lost acknowledgement | AC-Out | 20 s | 41 | Matched, then verified a fresh cut |
| Lost acknowledgement, continuing descent | AC-In 2 | 22 s | 48 | Matched, verified a fresh cut, one further cut pending at cutoff |
| Lost acknowledgement, longer repeat | AC-In 2 | 36 s | 77 | Matched, then verified all three fresh cuts |
| Stalled response and cloud at target | AC-Out | 20 s | 42 | Ambiguous, no further command |
| Rating changed | AC-Out | 20 s | 12 | Blocked on rating mismatch |
| Gradient changed | AC-Out | 20 s | 13 | Blocked on gradient mismatch |

All six fault runs lost the first acknowledgement. None repeated the uncertain command or counted it as a timely confirmation.

## Recovery checks with the stock controller

Five earlier isolated runs used Total mode, single-register `adaptive` polling, 5%/s and the pinned Venus OS 3.90 beta22 controller. The first 8,950 W command lost its acknowledgement in each run. The driver under test sent no duplicate. Command counts refer only to the loopback emulator.

| Scenario | Position | Time | Outcome |
|---|---|---:|---|
| Clear sky, restart delay | AC-Out | 20 s | Matched, then verified one fresh cut to 5,094 W |
| Clear sky, continuing descent | AC-In 2 | 22 s | Matched, then verified one fresh cut to 5,094 W |
| Stalled response and cloud within 5 W of the target | AC-Out | 20 s | Implausible AC drop, no further command |
| Rating changed to 20 kW | AC-Out | 20 s | Rating mismatch blocked further commands |
| Gradient changed to 0.5%/s | AC-Out | 20 s | Gradient mismatch blocked further commands |

The matched sessions allowed reductions only. The original uncertain command stayed outside the timely confirmation count. The two delay models need the separate staircase experiment to distinguish their behavior.

## Stock controller results before the additional checks (e799a2c)

One run per row, Total mode, 45 s, 200 ms round trip, 2 s AC response delay, 5%/s ramp. The battery starts full. Available PV stays at 12 kW. House demand is 9 kW, falls to 3 kW at second 12 and rises to 15 kW at second 28. All six runs reached 5,950 W peak net export. Energy is the sum of one-second Quattro balance samples. Independent process startup and D-Bus scheduling can shift a request by one tick.

| PV position | Polling | PV reads | Verified writes | Net export, Wh | Battery discharge, Wh |
|---|---|---:|---:|---:|---:|
| AC-Out | 1 s | 42 | 4 | 17.15 | 72.12 |
| AC-Out | 5 s | 10 | 4 | 23.64 | 63.53 |
| AC-Out | Adaptive | 40 | 4 | 17.23 | 67.70 |
| AC-In 2 | 1 s | 41 | 5 | 16.33 | 69.19 |
| AC-In 2 | 5 s | 10 | 4 | 22.37 | 58.46 |
| AC-In 2 | Adaptive | 42 | 5 | 16.33 | 69.19 |

The faster policies reduced cumulative export relative to 5 s polling and increased battery discharge. All 26 dispatched limits were confirmed. No limit reversed direction within this short window. The 30 s rise hold extends past the end of the rebound observation.

Four separate 36 s runs used adaptive polling. Per Phase requested 5,950 W first at both positions. The two Total runs with a lost first acknowledgement each reconnected once and matched the 8,950 W cap with AC samples. Both entered cuts-only mode without repeating the uncertain command. They confirmed three subsequent reductions on AC-Out and four on AC-In 2.

## Decision comparison with kcbam

This comparison isolates [our PowerLimiter](../src/dbus_huaweisun2000_pvinverter/power_limiter.py) and the [upstream limiter at f8480a6](https://github.com/kcbam/dbus-huaweisun2000-pvinverter/blob/f8480a673beb7daa1aa75a939e904311f98c74b7/power_limiter.py). Both used default parameters at 30,000 W. The separate reference file stayed outside this repository. This excludes transport delays, physical response and the rest of either driver.

To reproduce, start each case at full rating. Send the indicated sequence at five-second intervals starting at second 0. Hold the final request with five-second heartbeats until the end of the window. At each integer second call our `update(t, request_or_None)`. For the reference call `request(watts, t)` on request ticks and `decide(t, min(12000, previous_cap))` every second. Count a changed decision or a proposed reference write, acknowledge it immediately with `written(level, t)`, and use `watt(level)` as the new reference cap.

| Request sequence | Our decision | Reference decision |
|---|---|---|
| 9 kW → zero at 5 s, 60 s window | Zero at 5 s | Zero at 15 s |
| 9 → 6 → 3 → 0 kW at 5 s intervals, 60 s window | Four changes | Two changes, skips 6 and 3 kW |
| 3 → 12 kW at 20 s, 90 s window | Raises at 50 s | Raises at 50 s |
| 8,950 / 8,990 / 8,910 / 9,030 W repeated six times | Two changes | One change |
| 9 kW for 60 s | One change | One change |

The earlier zero decision comes with a trade-off in write frequency. The reference uses a percentage step and a write budget. The lab uses a watt limit and does not establish a hardware endurance budget. These results cannot establish faster AC response on a physical inverter.
