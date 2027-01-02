# Development and integration tests

[Technical guides](README.md) · [Contributing](../CONTRIBUTING.md)

## Project layout

- `src/dbus_huaweisun2000_pvinverter/` - packaged Python source
- `tests/` - unit, property, state machine and integration tests
- `ci/` - coverage thresholds, comparisons and the isolated monitoring checks
- `tools/` - analysis, simulation and the [standalone read-only diagnostic](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Power-diagnostics#read-power-limits-without-the-driver)
- `service/` - run scripts used by the Venus OS init system
- `docs/` - technical guides for this version of the driver

`main.py` assembles the service and owns cleanup order. `bootstrap.py` handles discovery, `lifecycle.py` tracks GLib timers, worker replies and signals, and `diagnostics.py` publishes optional monitoring data. The [history layer](history-storage.md) separates file validation and replacement from background scheduling.

### Startup and shutdown

The service waits for a configured host without a deadline. Once a host is available, discovery and history loading share a 120-second startup budget. Each device or history operation has a 60-second limit. Missing static data triggers a retry after up to ten seconds. A timeout stops startup and exits with status 1 so a supervisor can restart the service.

One [device worker](../src/dbus_huaweisun2000_pvinverter/device_worker.py) handles discovery, history reads and subsequent polling. GLib processes signals and settings changes while checking startup results every 50 ms. The asynchronous GX time zone request has a two-second D-Bus timeout and falls back to OS local time on error. The startup loop allows three seconds for that callback. Changing the host or another restart-only setting requests [orderly shutdown](history-storage.md#shutdown). Position and custom name changes still apply in place.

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

The separate [monitoring job](../ci/monitoring.sh) runs five Venus checks with loopback networking only, a read-only repository and temporary storage. The local command requires the pinned image in Docker's cache. Pass `--pull` to fetch the image before starting the containers. The job covers the monitoring stack, the private ESS lab, slow storage with SIGTERM, 1,000 service cycles and a [real svscan test](../tests/integration/check_supervisor.sh) with a two-second shutdown delay. The latter uses a synthetic process and D-Bus replies in disposable filesystems. It also runs the [stalled worker test](../tests/integration/check_stalled_worker.py) with a real GLib loop, PyModbus and `supervise`. A loopback server withholds a response. The test advances the age of the pending poll, then waits for actual shutdown and startup. A new PID must obtain fresh power, with one connection at a time and only FC03 reads. See [guarded driver updates](driver-update.md) for the recovery protocol. See the [controller lab](venus-controller.md) for the optional AArch64 binary test. The standard CI job uses simulated peers and requires no firmware packages. The main CI job also saves the accelerated 30-day run as `monitoring-soak.json`.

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
HUAWEI_STRESS=1 python3.12 -m pytest -q tests/test_power_properties.py tests/test_watchdog_properties.py tests/test_gx_coherence.py --hypothesis-show-statistics
```

Hypothesis stores failures locally in `.hypothesis/` and prints reproduction data. Preserve a minimized failure as a regression test. The examples exercise software models and simulated devices. Physical inverter timing and recovery require separate validation.

The [mutation plan](../tools/mutate_driver.py) changes individual comparisons, boolean conditions, signs and arithmetic operators. It covers block reads, polling and expiry, D-Bus publication, meter energy, history validation, write retries, GLib callbacks, Shadow estimates, GX matching, restart budgeting and power limits. It checks each original test module before changing one operator at a time in a temporary copy. A failing test names the detected change in `killed_by`. A broken baseline, collection failure, skip or timeout invalidates the run. Unreviewed survivors cause a nonzero exit. Reviewed equivalents remain in the raw survivor count. The score describes only the selected mutations and cannot establish device safety.

[Watchdog tests](../tests/test_poll_watchdog.py) advance a virtual clock by 15, 30, 60 and 300 seconds during each of the PV, meter and readiness reads. The [private Venus check](venus-controller.md#test-acpowerlimit-on-a-private-d-bus) also stalls a worker past the deadline under GLib and reads the offline values from a separate D-Bus connection before releasing the worker.

The [GX coherence tests](../tests/test_gx_coherence.py) shuffle reply order, replay delayed callbacks and vary the timing of charge-limit changes on both grid and island. The [restart tests](../tests/test_recovery.py) cover repeated stalls, the rolling budget, identity mismatches and damaged journals.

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
