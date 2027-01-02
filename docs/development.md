# Development and integration tests

[Technical guides](README.md) · [Contributing](../CONTRIBUTING.md)

## Project layout

- `src/dbus_huaweisun2000_pvinverter/` - packaged Python source
- `tests/` - unit, property, state machine and integration tests
- `ci/` - coverage thresholds, comparisons and the isolated monitoring checks
- `tools/` - analysis, simulation and the [standalone read-only diagnostic](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Power-diagnostics#read-power-limits-without-the-driver)
- `service/` - run scripts used by the Venus OS init system
- `docs/` - technical guides for this version of the driver

The service entry point in `main.py` assembles the Venus adapters. The driver keeps these responsibilities separate.

| Modules | Responsibility |
| --- | --- |
| [runtime](../src/dbus_huaweisun2000_pvinverter/runtime.py), bootstrap, lifecycle | Verify the device, own the worker lifetime and close resources in order. |
| [settings_schema](../src/dbus_huaweisun2000_pvinverter/settings_schema.py), settings | Validate device assignments and position separately from LocalSettings and GUI callbacks. |
| [modbus_session](../src/dbus_huaweisun2000_pvinverter/modbus_session.py), [pv_reader](../src/dbus_huaweisun2000_pvinverter/pv_reader.py) | Bind discovery and diagnostic reads to one connection. Build a typed measurement batch before releasing values to the D-Bus adapter. |
| [read_dispatch](../src/dbus_huaweisun2000_pvinverter/read_dispatch.py), poll_cycle | Submit reads and post completions separately from expiry, ordering and publication decisions. |
| [gx_plan](../src/dbus_huaweisun2000_pvinverter/gx_plan.py), [gx_events](../src/dbus_huaweisun2000_pvinverter/gx_events.py), victron_reader | Validate the immutable request plan, withdraw estimates on selected signals and coordinate asynchronous requests. |

The [history layer](history-storage.md) separates file validation and replacement from background scheduling. The [architecture tests](../tests/test_architecture.py) also keep the independent launcher free of driver, transport and D-Bus dependencies.

### Offline simulations

The original simulation scripts keep their command lines and imports. The modules below separate decisions from device behavior and test infrastructure.

| Component | Responsibility |
| --- | --- |
| [ESS planner](../tools/ess_planner.py) and [inverter model](../tools/ess_inverter.py) | Decide when to request limits and model the independent readback, power ramp and expiry. |
| [Power model](../tools/ess_power_model.py), [supply](../tools/ess_supply.py), [transport](../tools/ess_transport.py) and [lab paths](../tools/ess_lab_paths.py) | Check electrical evidence, coordinate the simulated plant and publish equivalent readings for the in-memory and paired Smart Dongle models. |
| [Reserve policy](../tools/reserve_policy.py) and [budget plant](../tools/budget_plant.py) | Apply the reserve rules separately from demand, generation and energy accounting. |
| [Private bus](../tools/private_dbus.py), [Quattro site](../tests/integration/venus_site.py) and [monitoring fixtures](../tests/integration/venus_monitoring.py) | Own the disposable daemon and workers, the electrical measurements and the Venus interface checks. |

Run `python3.12 -m pytest -q tests/test_ess_parity.py` to compare exact command times, effective limits, discharge, export and write counts with reference cases from `255e207`. The tests also compare the in-memory inverter with a local Smart Dongle emulator after a refusal or lost acknowledgement. Review any change to these expectations against the physical meaning of the affected scenario.

### Startup and shutdown

The service waits for a configured host without a deadline. Once a host is available, discovery and history loading share a 120-second startup budget. Each device or history operation has a 60-second limit. Missing static data triggers a retry after up to ten seconds. A timeout stops startup and exits with status 1 so a supervisor can restart the service.

One [device worker](../src/dbus_huaweisun2000_pvinverter/device_worker.py) handles discovery, history reads and subsequent polling. GLib processes signals and settings changes while checking startup results every 50 ms. The asynchronous GX time zone request has a two-second D-Bus timeout and falls back to OS local time on error. The startup loop allows three seconds for that callback. Changing the host or another restart-only setting requests [orderly shutdown](history-storage.md#shutdown). Position and custom name changes still apply in place.

### Optional process watchdog

The service script preserves the existing launch path by default. With `DBUS_HUAWEISUN2000_PROCESS_WATCHDOG=1` in the service environment, `supervise` runs a [separate Python launcher](../src/dbus_huaweisun2000_pvinverter/process_watchdog.py). It owns one child and waits for exit before returning control to `supervise`. Starting the driver module directly does not enable this option. Validate the installation in isolation before enabling it on a GX.

- GLib writes a one-byte heartbeat to a private nonblocking pipe once a second, including during asynchronous discovery and cooldown. The launcher allows 120 seconds for the first heartbeat and 30 seconds thereafter. Only the GLib loop can demonstrate progress.
- On heartbeat expiry the launcher kills and reaps its own child. An ordinary stop forwards SIGTERM and allows ten seconds for cleanup before forcing termination. A lost heartbeat pipe stops the driver. A shared file lock stays held while either process still owns it, even if the launcher exits first.
- On Linux the launcher samples the child's resident memory once per minute and logs a warning at 128 MiB. This provisional threshold only triggers a warning. A forced restart can lose queued history.
- The launcher reserves each start in `/run/dbus-huaweisun2000-pvinverter-watchdog.json`. A clean exit refunds that start. Failures impose delays of 5 seconds, then 30 seconds. After three failures in a rolling hour, the next launch waits for the oldest failure to expire. An unreadable budget, unavailable lock or failed reservation pauses launches for 60 seconds before retrying. This budget also covers crashes before discovery.
- The [device recovery journal](shadow-mode.md#supervised-recovery) is independent. The launcher and device delays can add up. The driver saves identity before service registration and saves the first verified power rating on the worker before publishing the sample. A failed checkpoint blocks publication. Temporary journals are local to one boot.

The launcher relies on the OS and `supervise`. If the child cannot exit, the launcher waits. If both processes fail to make progress, recovery may need operator intervention. The lock only covers cooperating launches. The launcher never opens a Modbus connection or sends a power command.

### Shadow Mode inputs

`InverterSnapshot` and `MeterSnapshot` validate raw fields before pairing them. `BatterySnapshot` carries voltage, state of charge, BMS and VE.Bus current limits and the combined solar charger power. `GridSnapshot` combines the pair and battery with the grid setpoint, battery flow and phase mode. The grid calculation reads this immutable snapshot. `PowerLimitDecision` keeps target and limit in whole watts. These types distinguish units and clock domains during static checks. The D-Bus adapters still handle heterogeneous fields and validate values at runtime.

## Local workflow

1. Install tooling and dependencies:

   ```bash
   python3.12 -m pip install --upgrade pip
   python3.12 -m pip install -e '.[dev]'
   ```

2. Run quality checks locally:

   ```bash
   black --check .
   flake8 .
   flake8 --select=C901 --max-complexity=10 src tools ci service/manage.py
   python3.12 -m mypy --strict src tools ci service/manage.py
   python3.12 tests/integration/check_pymodbus.py
   pytest --maxfail=1 --disable-warnings -q
   bash ci/monitoring.sh
   bash docker/test_install_uninstall.sh
   ```

3. Reproduce the GitHub Actions pipeline with [act](https://github.com/nektos/act):

   ```bash
   act -j ci
   # On Apple silicon you may need:
   act -j ci --container-architecture linux/amd64
   ```

4. See [CONTRIBUTING.md](../CONTRIBUTING.md) for additional guidelines.

The separate [monitoring job](../ci/monitoring.sh) runs seven Venus checks with loopback networking only, a read-only repository and temporary storage. The local command requires the pinned image in Docker's cache. Pass `--pull` to fetch the image before starting the containers. The job covers the monitoring stack, the private ESS lab, the GX benchmark, slow storage with SIGTERM, 1,000 service cycles, 1,000 private bus sessions and a [real svscan test](../tests/integration/check_supervisor.sh) with a two-second shutdown delay. The latter uses a synthetic process and D-Bus replies in disposable filesystems. It also runs the [stalled worker test](../tests/integration/check_stalled_worker.py) with a real GLib loop, PyModbus and `supervise`. The test advances the age of an unanswered FC03 poll. Two additional scenarios block GLib on a lock and on a private D-Bus peer. They shorten the launcher deadlines to eight seconds for startup and two seconds between heartbeats. Each test waits for process replacement and fresh power from the emulator. Exactly two successive connections, no overlap and FC03 reads only are required. See [guarded driver updates](driver-update.md) for the recovery protocol. See the [controller lab](venus-controller.md) for the optional AArch64 binary test. The standard CI job uses simulated peers and requires no firmware packages. The main CI job also saves the accelerated 30-day run as `monitoring-soak.json`.

### Diagnosing a monitoring crash

Run `bash ci/monitoring.sh` with the pinned image. The script prints each check to stderr and enables Python's fault handler for the six Python entry points. For exit code 139, save the last stage name and all thread stacks before rerunning. The offline publication exception in `check_monitoring_stack` is injected to verify recovery. The JSON result with `"recovered": true` confirms that scenario completed.

The [ESS lab](../tools/simulate_dbus_power_limit.py) starts a fresh D-Bus daemon for each session, but GLib reuses the process-wide default context. Closing a connection queues a `Disconnected` signal. Stop and join the loop worker, detach signal matches and message filters, then unexport services while their buses are still open. Close the connections and keep the objects alive until GLib has dispatched the queued disconnects. The [session shutdown check](../tests/integration/check_venus_ess.py) verifies both client and server callbacks before another session can start, including when a scenario raises an exception.

The [bus cycle check](../tests/integration/check_bus_cycles.py) injects two failed `AddMatch` calls after dbus-python installs local receivers. It verifies retry and cleanup while the bus is still connected. After ten warmup sessions, each of 1,000 sessions starts a private daemon, registers 22 GX receivers, exports a PV service, verifies a readback and closes the session. Every 50 sessions the test requires zero surviving services, dead weak references to peers and receivers, no pending GLib events and unchanged descriptor and thread counts. Sampled RSS growth after warmup must stay below 16 MiB. The check measures the isolated test process.

### GX polling performance

The [isolated GX benchmark](../tests/integration/check_gx_performance.py) runs the same reader with individual and grouped requests on a private session bus. Synthetic peers expose the two MPPTs, a three-phase VE.Bus system, settings and two battery services. Every poll must reproduce the entire expected snapshot. After warmup the test alternates 100 polls of each implementation and records p50, p95, p99, process CPU time and resident memory. A separate pass counts binary D-Bus traffic on this disposable daemon. The JSON report appears in the monitoring job summary.

The two-MPPT fixture requires at least 25% fewer calls than the 74-call reference, with no increase in serialized bytes. The grouped run needs 54 calls. A second fixture adds 60 unused VE.Bus fields. After the first oversized reply the driver reads individual AC paths, uses 62 calls and must still stay within the scalar byte count. The test also checks tail latency, CPU and RSS growth with headroom for shared runners. CPU and memory include the simulated peers. Real service trees can have additional paths, and container timings do not predict Cerbo latency. The driver still checks each selected owner twice and keeps its two-second polling deadline.

## Driver coverage and mutation tests

See the [validation history](validation-history.md) for earlier results through `5bb5fab`.

Install the development dependencies and run these checks with Python 3.12. The tests use synthetic inputs, in-memory adapters and local TCP sockets. No GX connection, inverter address or private recording is required.

[Architecture tests](../tests/test_architecture.py) check imports in the driver and tools. Among the tools, only `read_power_limits.py` connects to a physical inverter. Offline tools cannot import it. The calculation modules work with [immutable measurements and decisions](../src/dbus_huaweisun2000_pvinverter/samples.py). Simulators may use the dedicated local TCP emulator or the private D-Bus lab. They must not import the physical Modbus client. A [pytest audit hook](../tests/conftest.py) rejects non-loopback IP connections, binds and datagram sends in the test process. It does not isolate arbitrary subprocesses or replace network isolation for the Venus lab.

CI shuffles test items using the GitHub run ID. To reproduce an order, pass that number as the seed, for example `python3.12 -m pytest -q --shuffle-seed=42017`. Omit the option for collection order.

| Scope | Statements | Branches | Combined |
| --- | ---: | ---: | ---: |
| Driver (`src/`) | ≥ 99% | ≥ 98% | Report only |
| Tools (`tools/`) | Report only | ≥ 95% | ≥ 95% |

```bash
export PYTHONPATH="$PWD/src:$PWD/tools"
reports="$(mktemp -d)"
export COVERAGE_FILE="$reports/coverage"
python3.12 -m coverage run --branch --source=src,tools,service -m pytest -q &&
python3.12 -m coverage report --include=service/manage.py --precision=2 --fail-under=95 &&
python3.12 -m coverage json -o "$reports/coverage.json" &&
python3.12 ci/quality.py "$reports/coverage.json" &&
python3.12 tools/mutate_driver.py > "$reports/mutations.json"
```

[CI](../.github/workflows/python-ci.yml) checks each threshold against unrounded counts from a single run. [The checker](../ci/quality.py) also verifies that the report covers every Python source file in both trees. The summary shows percentage-point changes against the first parent of the PR head or pushed commit when the earlier suite runs successfully. On a PR the current checkout includes GitHub's test merge. An unavailable comparison never bypasses the current thresholds. For local comparisons pass `--previous /path/to/earlier-coverage.json` to the checker.

CI also requires at least 95% combined line and branch coverage of the standalone update helper. [Update tests](../tests/test_driver_update.py) terminate a child process after each script replacement, both package moves and the start of health verification. They restore files from disk and compare their contents with the original installation. A separate Venus test exercises real daemontools with a simulated service and rejects a changed inverter serial.

The [monitoring contract](../tests/monitoring_paths.txt) lists the D-Bus paths, initial Python value types and access flags of the PV service with meter diagnostics, health, Shadow and the power probe enabled. Review any change to this file against the public interface. Separate tests check live transitions and the read-only indicators. The [PyModbus loopback test](../tests/integration/check_pymodbus.py) records the function code of every request and requires FC03 throughout its monitoring scenarios.

[Hypothesis tests](../tests/test_power_properties.py) cover signed meter data, PV limits, invalid and stale measurements, daily energy, polling backoff and available charging power. The state machine mixes source transfers, missed commands, outages and restarts with a saved journal. For longer local runs use up to 20,000 examples per property and 500 sequences of up to 50 steps.

```bash
HUAWEI_STRESS=1 python3.12 -m pytest -q tests/test_power_properties.py tests/test_watchdog_properties.py tests/test_gx_coherence.py tests/test_shadow_outages.py --hypothesis-show-statistics
```

Hypothesis stores failures locally in `.hypothesis/` and prints reproduction data. Preserve a minimized failure as a regression test. The examples exercise software models and simulated devices. Physical inverter timing and recovery require separate validation.

The [Shadow outage tests](../tests/test_shadow_outages.py) take GX, BMS and Modbus offline together and restore them in all six orders. They replay old replies and callbacks before and after recovery. The state machine mixes those faults for up to 30 steps per example (50 examples by default, 500 with `HUAWEI_STRESS=1`). Only two fresh synchronized pairs may re-establish the grid estimate.

The [mutation plan](../tools/mutate_driver.py) changes individual comparisons, boolean conditions, signs and arithmetic operators. For GX subscriptions it also omits individual registration, cleanup and revocation calls. It covers block reads, polling and expiry, D-Bus publication, meter energy, history validation, write retries, GLib callbacks, Shadow estimates, GX matching, restart budgeting and power limits. It checks each original test module before applying one change at a time in a temporary copy. A failing test names the detected change in `killed_by`. A broken baseline, collection failure, skip or timeout invalidates the run. Unreviewed survivors cause a nonzero exit. Reviewed equivalents remain in the raw survivor count. The score describes only the selected mutations and cannot establish device safety.

[Watchdog tests](../tests/test_poll_watchdog.py) advance a virtual clock by 15, 30, 60 and 300 seconds during each of the PV, meter and readiness reads. The [private Venus check](venus-controller.md#test-acpowerlimit-on-a-private-d-bus) also stalls a worker past the deadline under GLib and reads the offline values from a separate D-Bus connection before releasing the worker.

The [receiver lifecycle tests](../tests/test_gx_lifecycle.py) simulate a full day of rejected D-Bus subscriptions with failed cleanup. They check the callback count, retry schedule, recovery and release of reader references. The [private bus check](../tests/integration/check_bus_cycles.py) repeats the combined failure with the Venus D-Bus bindings before running its service cycles.

The [subscription tests](../tests/test_service_subscriptions.py) deny each signal individually, combine missing BMS, SOC, VE.Bus and MPPT receivers and exercise retry and disconnection during polling. The [GX coherence tests](../tests/test_gx_coherence.py) shuffle reply order, replay delayed callbacks and vary the timing of charge-limit changes on both grid and island. Short outages are injected while replies are in flight and between polls. The tests check invalidation at the first signal, before any restoration. The [restart tests](../tests/test_recovery.py) cover repeated stalls, the rolling budget, identity mismatches and damaged journals. The [process tests](../tests/test_process_watchdog.py) exercise real children, pipe failure, inherited locks, stop signals and forced shutdown. The [budget tests](../tests/test_process_budget.py) check exact rolling-hour boundaries.

The [combined failure tests](../tests/test_watchdog_properties.py) vary the age of the previous PV sample, the worker delay, timer ordering and D-Bus availability. Each sequence contains up to five failed polls followed by recovery. The extended run uses 1,500 examples. The [shared test adapters](../tests/driver_lab/) provide synthetic measurements, a Modbus client, a D-Bus registry, a virtual clock and a controllable worker. The Venus adapter restores platform imports after loading the service. Import isolation is checked in fresh Python processes in both collection orders.

The [recovery tests](../tests/test_history_recovery.py) interrupt a child process before each rename. The [writer tests](../tests/test_history_writer.py) simulate full and read-only storage, pending updates, retry scheduling and shutdown. The [lifecycle tests](../tests/test_lifecycle.py) cover startup, termination during a read and callback exceptions. For a wall-clock check with GLib and disk delays up to 60 seconds, use the [isolated Venus container](venus-controller.md#test-acpowerlimit-on-a-private-d-bus).

## Offline monitoring soak

Run [the soak harness](../tests/soak_monitoring.py) from the repository root with the development dependencies installed. It runs the driver's polling coordinator, meter, readiness and Shadow logic against in-memory data. It has no inverter address option. The default run advances a virtual clock through 30 days with a two-second poll interval and 10,000 injected failures.

```bash
python3.12 -IB tests/soak_monitoring.py --seconds 240 --outages 8
python3.12 -IB tests/soak_monitoring.py
```

The four repeating faults are a missing reply, a transport exception, a failed read during a D-Bus outage and a reply delayed by 15 seconds. The harness checks that the watchdog clears power and limits before each delayed reply, counts the failure once, and recovers before the next outage. It checks the one-worker limit, simulated session counts, the absence of a writable power limit and the retry schedule. With these synthetic timings, a 15-second delay followed by the first 5-second backoff gives 20 seconds to recovery.

The JSON report includes CPU time, elapsed time, peak resident memory, sampled descriptor counts and Python allocation counts. The harness fails on a change in the final descriptor count, a sampled increase, or growth above 4,096 allocated blocks after warmup. The allocation allowance covers the bounded report and runtime caches. These checks can detect regressions but cannot rule out every leak. `p99_cycle_ms` is the upper bound of a power-of-two histogram bucket. In accelerated runs it measures host processing time.

For a wall-clock run, use a locally cached Venus image with networking disabled. The following command runs for 24 hours. Use `--seconds 259200` for 72 hours or `--seconds 125 --outages 4` for a short check of all four faults.

```bash
docker run --rm --pull=never --platform linux/amd64 --network none \
  --read-only --tmpfs /tmp --tmpfs /run -v "$PWD:/workspace:ro" -w /workspace \
  --entrypoint python3 \
  victronenergy/venus-docker@sha256:41432b730af7e3cb1268713e1f17bf12561d1b662f1b82520b52a9daafdd2882 \
  -IB tests/soak_monitoring.py --realtime --seconds 86400
```

Wall-clock mode uses a GLib loop and a single background thread. It reports the largest delay beyond the one-second watchdog interval. Both modes use an in-memory device and bus. Use the private D-Bus and TCP loopback checks above to verify those transports separately. Neither test measures a physical Smart Dongle's response time.

## Strict type checks

Run the type and complexity checks from the repository root with the development dependencies installed. CI flags functions with McCabe complexity above 10 in the driver and tools.

```bash
python3.12 -m mypy
python3.12 -m flake8 --select=C901 --max-complexity=10 src tools ci service/manage.py
```

The [mypy configuration](../pyproject.toml) checks `src/`, `tools/`, `ci/` and `service/manage.py` in strict mode for Python 3.12. The [local stubs](../typings/) describe the subset of PyModbus, D-Bus, GLib and Victron APIs used here. They are for static analysis only and stay outside the driver package. Keep runtime validation for dynamic D-Bus values and recorded JSON. Run the private Venus integration checks when changing the platform bindings.

## Docker playground

Launch the simulator stack with:

```bash
docker compose -f docker-compose.dev.yml up --build
```

Run the heavier install/runtime/uninstall integration check with:

```bash
docker compose -f docker-compose.dev.yml -f docker-compose.install-test.yml up --build --abort-on-container-exit --exit-code-from venus
docker compose -f docker-compose.dev.yml -f docker-compose.install-test.yml down --volumes --remove-orphans
```

The playground pins the simulator to Modbus unit `1` explicitly, while the real driver default remains `0` until configured.

The install integration test enables Smart Meter indicators in the test container.
It checks that D-Bus reports 5800 W AC and 6200 W DC from the inverter alongside
−1050 W in Huawei diagnostics and +1050 W on the meter display. It checks
the daily totals, power directions, history labels, switch instance and absence of
period controls over D-Bus.
Visual acceptance on a GX display and VRM requires a live installation.
CI also runs a separate TCP compatibility test with the installed PyModbus library,
outside the pytest process that uses unit-test stubs. It checks client creation,
register reads, scaling, range reads, and Modbus exception handling against a
small server implemented with Python's standard library. The Venus container
upgrades dependencies to the newest versions allowed by `pyproject.toml` and runs
the same compatibility test before starting the driver, so an older package
preinstalled in the image cannot hide an incompatible dependency update.
CI audits installed dependencies with `pip-audit`, always cleans up the Compose
stack, and retains coverage, mutation results, audit results and failure logs for seven days.
Actions are pinned to commit SHAs and test images to digests; Dependabot checks
Actions, Python dependencies, and Compose images weekly.
