# Huawei ESS timing lab for Venus OS 3.90

The [private controller test](../tests/integration/check_timed_ess.py) runs the pinned Victron hub4control 1.4.6 binary with a synthetic grid, three Quattros and a 30 kW SUN2000. Only this laboratory exports a writable limit. All FC03 and FC16 frames go to a paired loopback emulator. There is no device address option. The installed driver, Smart Meter, Shadow capture and timer trial remain independent.

## Reproduce the experiments

Run from the repository root. The paired request sweep uses virtual time and no sockets.

```bash
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5
python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 0.5
```

For real-time controller runs use the [existing isolated Venus setup](../README.md#test-with-the-victron-venus-os-390-controller). The commands below assume the verified package tree is already present at `$lab/root`.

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
  for policy in fixed-1s fixed-5s adaptive; do
    run_timed_ess --position "$position" --mode 1 --policy "$policy"
  done
  run_timed_ess --position "$position" --mode 2 --seconds 36
  run_timed_ess --position "$position" --case lost-ack --seconds 36 --trace
done
```

`--trace` adds incoming controller requests, per-second site samples and millisecond frame events. The wire clock starts two seconds before the first site sample for inventory. D-Bus requests are considered at the next site tick. The lab checks the sender PID on the private bus. Grid and battery measurements use modeled AC output even during a Huawei outage. The PV service only receives fresh decoded telemetry. The simulation separates register visibility, AC response and measurement age.

## Timing and recovery rules

- One exchange can be in flight. A tighter request takes precedence over a simultaneous poll. A queued rebound cannot replace a cut. A frame already sent can take effect after contact is lost.
- The adaptive intervals for a 40126 and 32080 read pair are 30 s during explicit unrestricted night, 5 s unrestricted by day, 1 s under a limit and 0.5 s for 6 s after a grid power drop of at least 3 kW. The grid signal is a proxy for a load change. A reply above 500 ms or a disconnect slows busy polling to 2 s for 10 s. The fixed baselines request pairs every 1 or 5 s. No policy builds a backlog of missed polls.
- A write acknowledgement reserves a verification read after 1 s. The deadline is 3 s **from dispatch**. No other command can pass verification. A stale PV sample over 6 s old blocks new requests. After 60 s without a fresh accepted request the timed experiment stops issuing commands. It assumes the last limit persists. It does not test automatic release, island operation or generator protection.
- On a missing acknowledgement or verification timeout, discard queued requests and reconnect after 2 s. Ignore old-session replies. Read device identity, 40125, 42014 and 42019. Require the expected configuration, matching 40126 and two independent AC samples between the new limit and 10 W below it, 1–3 s apart. The earlier AC sample must have exceeded the requested cap. A rise cannot qualify this way. The observation window is 100 s from the original dispatch.
- A match permits **fresh, tighter requests only**. Recheck identity, configuration and watt limit before each such dispatch. There is no retry of the uncertain command. A changed device, inconsistent limit, unobserved response or foreign owner inhibits commands. Two readings cannot establish exclusive ownership or rule out a competing change between a read and a write. A coincident fall in irradiance can resemble a response.
- `writes` counts dispatches, `confirmed` counts timely register confirmations and `recovery` records the later reconciliation outcome. A matched recovery never retroactively increments `confirmed`. `reversals` counts direction changes of dispatched limits. `first_dispatch_after_drop_ms` measures the next dispatch before load returns. It does not measure AC settling.

## Paired virtual-time sweep

Each 240 s trace includes 60 s of night, 90 s of daylight and five-second requests for 9 kW, zero and 10.5 kW starting at seconds 150, 165 and 185. Each seed adds the same 0–4,999 ms phase offset to all three transitions across policies. The [synthetic RTT distribution](../README.md#smart-dongle-latency-and-emergency-priority) is shared by request type and occurrence. Each row uses 1,000 seeds. Busy time includes inventory and verification.

| Ramp | Polling | Median channel busy | Zero verified within 3 s | Zero verified within 20 s | Median to verify |
|---|---|---:|---:|---:|---:|
| 5%/s | 1 s | 69.57% | 439 | 790 | 2,612.5 ms |
| 5%/s | 5 s | 25.53% | 664 | 829 | 1,537 ms |
| 5%/s | Adaptive | 28.87% | 528 | 807 | 2,214 ms |
| 0.5%/s | 1 s | 69.74% | 432 | 750 | 2,476.5 ms |
| 0.5%/s | 5 s | 26.30% | 641 | 789 | 1,520 ms |
| 0.5%/s | Adaptive | 29.58% | 508 | 768 | 2,041.5 ms |

The sweep measures from the first zero request. The median includes only confirmed results before the rebound. Missing confirmations remain in the denominator for both counts. These synthetic latencies favor leaving the link free for commands. No interval guarantees zero export.

## Stock controller results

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
