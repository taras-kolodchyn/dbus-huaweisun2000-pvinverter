# Contributing

Thanks for taking the time to contribute! This project is used on embedded devices, so
changes should be conservative and well-tested. Below is a short checklist to keep
things smooth.

## Getting started

1. Install the development dependencies:
   ```bash
   python3.12 -m pip install --upgrade pip
   python3.12 -m pip install -e '.[dev]'
   ```
2. Run the linters and unit tests before opening a pull request:
   ```bash
   black --check .
   flake8 .
   flake8 --select=C901 --max-complexity=10 src tools ci service/manage.py
   python3.12 -m mypy
   python3.12 tests/integration/check_pymodbus.py
   pytest --maxfail=1 --disable-warnings -q
   ```
3. (Optional) Smoke test the Docker playground:
   ```bash
   docker compose -f docker-compose.dev.yml up --build
   docker compose -f docker-compose.dev.yml down --volumes --remove-orphans
   ```

Run the [offline checks](docs/development.md#driver-coverage-and-mutation-tests) when
changing register decoding, freshness rules or Shadow Mode. Compare simulated
decisions and energy totals against the same inputs before and after a refactor.
Keep hardware and optional Venus imports out of offline calculation modules.

## Monitoring boundaries

Keep FC03 block selection and per-inverter caches in `block_reader.py`.
`connector_modbus.py` converts the results into measurements. Keep the original
monotonic start time with each PV observation through the entire cycle.
Validate scalar types and units when constructing snapshots in `samples.py`.
Keep Unix timestamps for recordings separate from monotonic deadlines.
`poll_cycle.py` serializes PV, meter and readiness reads. A failed publication
must invalidate that observation before further diagnostics.
Keep the deadline and failure transitions in `poll_watchdog.py`. Pass elapsed
time into the state machine. A cycle can report a failure only once, including
when a previous reading expires before the worker returns.
Keep the expiry timer on GLib. Discard late results before publication and
wait for the worker to return before resetting its caches or scheduling a retry.
`publication.py` updates the PV service, and `shadow_coordinator.py` matches
meter and GX data on the main thread. Neither the models nor the simulator
should acquire the real Modbus connection.

The PR workflow checks [coverage and mutations](docs/development.md#driver-coverage-and-mutation-tests).
When changing D-Bus paths, review initial types, access and the values after
loss of communication. Keep the monitoring service free of writable ESS limits.
Use the shared adapters in `tests/driver_lab/` instead of importing fixtures
from other test modules. Run the [offline soak](docs/development.md#offline-monitoring-soak)
when changing the worker, watchdog, or retry schedule.

## Coding guidelines

- Keep Python code formatted with `black` and follow the existing logging style
  (log via the module logger, avoid bare `print`).
- Avoid breaking backward compatibility with the Venus OS environment—changes
  should target the current Python 3.12 runtime on supported Venus OS releases.
- When adding configuration knobs, expose them via D-Bus or environment
  variables rather than hard-coding.
- Add or update tests whenever you touch behaviour that can be verified without
  hardware. Use dependency injection or fakes to keep tests deterministic.

## Submitting changes

- Open an issue describing the problem/feature before starting major work.
- Reference the issue in your pull request and give a short summary of the
  solution and testing performed.
- Update the [technical guides](docs/README.md) and relevant Wiki steps when
  behavior changes. Check release labels and redact screenshots before publishing.

Thanks again for helping improve the Huawei SUN2000 D-Bus driver!
