# Smart Dongle emulator and fault experiments

[Technical guides](README.md) · [Private lab setup and shell helpers](venus-controller.md)

Run from the repository root. These experiments use simulated equipment or saved data. Keep the lab isolated from real devices.

## Smart Dongle emulator

Add `--modbus` to send the simulated service's commands through the [local Smart Dongle emulator](../tools/simulate_smart_dongle.py). It pairs a TCP client and server on an ephemeral port on `127.0.0.1` and closes the listener before exchanging frames. It takes no host, port or GX settings. The only writable destination is the paired in-memory model. Each virtual second the test client reads power and limit with FC03 and sends any proposed watt command with FC16.

```bash
run_venus_test tools/simulate_dbus_power_limit.py --modbus --retained-limit \
  --device-ttl 90 --readback-delay 3 --ceiling-watts 11000
run_venus_test tools/simulate_dbus_power_limit.py --modbus --fault lost-ack
run_venus_test tools/simulate_dbus_power_limit.py --modbus --fault reboot --fault-second 8
run_venus_test tools/simulate_dbus_power_limit.py --modbus --device-ttl 90 \
  --retained-limit --fault refuse --fault-second 63
```

The following register behavior is specific to the emulator. Writes cover one whole register, most significant word first. The timing lab also accepts two exact FC03 blocks for [adaptive polling](timed-ess.md#adaptive-block-reads).

| Address | Words | Model |
| --- | ---: | --- |
| 30015 | 10 | Read-only synthetic serial, checked on each guarded loopback poll |
| 30075 / 32080 | 2 each | Read-only rating and modeled output in watts |
| 40125 | 1 | Independent cap from 0 to 1,000 in tenths of a percent |
| 40126 | 2 | Watt limit with delayed readback, bounded by the configured ceiling and percentage cap |
| 42014 | 1 | Starts enabled. Disabling drops the temporary watt limit and rejects changes to both limits |
| 42017 | 2 | Raw 500 or 5,000 for 0.5%/s or 5%/s |
| 42019 | 2 | Timer in seconds, 0 retains the cap in this model |

`--fault` affects the first request second unless overridden. `lost-ack` discards a successful reply. `refuse` rejects the command without changing the cap. Both require a command on that tick. `disconnect` removes feedback for one tick. `reboot` replaces the simulated planner while retaining the recovery record and inverter state. Neither restarts a real service.

Compare `set_value_result` (D-Bus return code), `result` (simulated transport outcome), `limit_watts` (usable readback) and `power_watts` (output). `command_count` includes renewals and attempts without an acknowledgement. The diagnostics group also exposes `Transport`, `Result`, `CommandCount`, `DeadlineSecond`, `ConfirmedSecond` and `FallbackState`.

## Smart Dongle latency and emergency priority

For repeated ESS requests, see the [timed controller experiment](timed-ess.md). It couples the pinned Venus OS 3.90 controller to the private Smart Dongle and three Quattros. The experiment compares fixed and adaptive polling, then checks what happens when a write acknowledgement is lost. The installed driver and the scheduled timer trial are independent of this lab.

The lab defaults to `adaptive-blocks`. It groups adjacent reads and keeps a dedicated 40126 verification after every acknowledged command. Run `python3 -IS tools/compare_ess_polling.py --seeds 1000 --gradient 5` to compare requests, link occupancy and missed confirmations with single-register polling. Support for these blocks on physical hardware remains unverified.

The [recovery checks](timed-ess.md#coincident-clouds-and-independent-observations) require independent site evidence and recheck the rating and gradient before resuming cuts. The [staircase experiment](timed-ess.md#repeated-reductions) compares two possible responses to repeated reductions. Run `python3 -IS tools/compare_ess_polling.py --staircase --gradient 5` to see AC output alongside limit readback.

[simulate_dongle_latency.py](../tools/simulate_dongle_latency.py) uses a virtual millisecond clock and synthetic Modbus frames. The default path stays in memory. An optional `--loopback` run creates a new private TCP pair on each reconnect and keeps the same simulated register bank. The delays and late callbacks are scheduled in the simulator. No address, GX settings, hardware or trial logs are used.

```bash
python3 -IS tools/simulate_dongle_latency.py --case fixed --trace
python3 -IS tools/simulate_dongle_latency.py --case slow-read --fifo --trace
python3 -IS tools/simulate_dongle_latency.py --case late-write --trace
python3 -IS tools/simulate_dongle_latency.py --compare 1000 --gradient 0.5 --seed 0
python3 -IS tools/simulate_dongle_latency.py --compare 1000 --gradient 5 --seed 0
run_venus_test tools/simulate_dongle_latency.py --case late-read --loopback --trace
run_venus_test tests/integration/check_smart_dongle.py
```

**Workload.** A previously identified 30 kW inverter produces 12 kW with a 30 kW limit. A burst of FC03 reads for power, rating, gradient and limit arrives at 50 ms intervals. A routine 9 kW request arrives at 200 ms and an emergency 0 W request at 250 ms. Both policies discard unsent ordinary commands at the trip and suppress later raises. Priority moves the emergency request ahead of queued telemetry. Neither policy interrupts an active exchange. Both reserve the next slot for register verification one second after a write acknowledgement. The separate `inflight` and `drop-write` cases start a normal command before telemetry.

**Timing assumptions.** A fixed exchange takes 200 ms. The seeded jitter experiment draws 80% of round trips from 50–350 ms, 15% from 351–2,000 ms and 5% from 2,001–10,000 ms, uniformly within each band. The same request type and occurrence get the same delay in each policy. Device processing occurs halfway through the round trip. The simulated output begins ramping after `--response-delay` seconds (default 2). The model retains the cap throughout the 120 s run. This distribution is synthetic and assumes no particular 42019 expiry on the physical device.

**Faults.** A read timeout (default `--timeout-ms 5000`) or lost link starts a new session after 2 s. Before sending a waiting cut, check the serial and obtain two matching limit readings. Reject replies from older connections even when transaction IDs repeat. An interrupted write or missing confirmation inhibits further commands in that run. The model never blindly repeats a write. A request still in transit when its session closes is modeled as undelivered. A previously accepted write can continue affecting AC power after the client has stopped waiting.

| Synthetic metric, seeds 0–999 | FIFO | Emergency priority |
| --- | ---: | ---: |
| Median queue wait | 1,251 ms | 153 ms |
| Median device acceptance | 1,519 ms | 324 ms |
| 95th percentile device acceptance | 9,413 ms | 4,984 ms |
| Confirmation within 3 s of the emergency | 433/1,000 | 748/1,000 |
| Median time to 0 W at 5%/s | 11.519 s | 10.324 s |
| Median time to 0 W at 0.5%/s | 83.519 s | 82.324 s |

Device acceptance was earlier in 954 pairs and equal in 46 at each ramp rate. Both policies confirmed 871 requests within the separate three-second window measured from FC16 dispatch. The other 129 runs comprised 108 confirmation timeouts and 21 ambiguous writes. `missed_3s` includes all unconfirmed runs and confirmations over three seconds from the trip. Percentiles include only observed events and report their sample counts.

Trace timestamps start at workload launch. Summary latencies start at the emergency. `accepted_ms`, `ramp_start_ms` and `zero_ms` use simulated device state. Only the acknowledgements and register replies reach the queue controller. `energy_10s_wh` integrates gross AC generation for ten seconds after the trip. Actual export, battery absorption, hardware latency and electrical protection remain unverified.

## Compound Smart Dongle faults

The [fault simulator](../tools/simulate_dongle_faults.py) runs 22 scenarios through the paired sockets with synthetic GX samples and ESS requests. Use the isolated `run_venus_test` function above. The optional guard is confined to this lab. It requires no GX service or installation settings.

```bash
run_venus_test tools/simulate_dongle_faults.py --scenario flapping --compare
run_venus_test tools/simulate_dongle_faults.py --scenario lost-renewal --gradient 5 --trace
for ttl in 10 30 60 90 120; do
  run_venus_test tools/simulate_dongle_faults.py --device-ttl "$ttl" --compare > "dongle-$ttl.json"
done
```

Each 210 s run starts at 12 kW available on a 30 kW model. ESS proposes 9 kW every 5 s starting at second 1. Both 0.5%/s and 5%/s run by default. The default 90 s timer assumes expiry even under continuous polling. This is a hypothesis about 42019. `--compare` adds the original source policy to each experiment.

| Event | Guarded model with 90 s timer |
| --- | --- |
| Initial acknowledgement lost, including a subsequent outage | Confirm the changed 40126 by reading it. No immediate resend. |
| Acknowledgement lost on renewal | Stop at `unknown-renewal`. An unchanged limit cannot confirm a new expiry. |
| Refused write or readback later than the 3 s window | Stop even if the new value eventually appears. |
| Confirmed cap, output stuck above it | Stop at `ac-stalled` after 12 further qualifying samples without a drop greater than 10 W. A 10 s delay followed by normal ramping passes. |
| External change, including during an outage | Leave the other limit alone. An identical external value cannot be detected this way. |
| Partial read or dongle restart | Discard incomplete telemetry. Require two consistent reads and retain the original command time. |
| Inverter restart | Model zero output during the restart. Compare retained and cleared limits. An unexpected reset blocks control. |
| 36 two-second outages in 180 s | 37 attempts become 7 over the full run, including 6 renewals. The cap stays at 9 kW. With stalled AC the guard stops after one attempt. |
| Stale GX or generator transfer during an outage | Request zero when communication and ownership permit. After stale GX data, require three fresh grid proposals before raising the cap. |

`--trace` samples before each command. `ac_w` and `readback_w` come from FC03. `device_ac_w` and `device_w` are hidden fixture values for verification only. `attempts` includes rejected writes and `renewals` counts same-value attempts. `accepted` counts accepted FC16 watt writes, including those with a discarded reply. A restart models timed unavailability on the existing socket pair.

Blocking stops new commands for the run. It cannot hold a cap after device expiry or guarantee that AC power falls. In `timer-offline` the 90 s cap expires at second 91 while feedback is unavailable. The model sees the ceiling at second 94 and reapplies the cap at second 95. With shorter timers the recovery record is too old and the model stays blocked.

## Rehearse a cold restart with a disk journal

```bash
python3 -IS tools/simulate_ess_restart.py
# Keep synthetic transactions in a new directory for inspection.
python3 -IS tools/simulate_ess_restart.py --directory "$(mktemp -d)/journal"
```

The [restart experiment](../tools/simulate_ess_restart.py) uses a simulated 30 kW inverter. Each transaction has a new private file. It flushes the planned limit and directory before dispatch, then appends the acknowledgement and matching register readback as separate durable records. Chained checksums detect corruption and ordering errors. They cannot authenticate a writer or detect replacement with an intact older file.

A separate process reads the files after the writer exits. The model compares device identity, boot ID, synchronized UTC, uptime and the original ESS and timer deadlines. It requires two consecutive agreeing readings and grid evidence. A pending dispatch stays ambiguous even when the readback matches. A changed cap can belong to another controller. A confirmed match only permits fresh evaluation (`requalify`). No branch restores 100%, renews an old command or authorizes control. An identical external command cannot be distinguished from the original. This exercises process loss with modeled reboot clocks. It cannot establish filesystem durability during physical power loss.
