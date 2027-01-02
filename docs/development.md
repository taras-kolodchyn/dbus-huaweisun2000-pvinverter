# Development and integration tests

Run commands from the repository root. See the [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) for released installation steps.

## Project layout

- `src/dbus_huaweisun2000_pvinverter/` - packaged Python source
- `tests/` - self-contained unit tests with lightweight stubs
- `service/` - run scripts used by the Venus OS init system
- `docs/` - technical guides for this version of the driver

## Local workflow

1. Install tooling and dependencies:

   ```bash
   python3.12 -m pip install --upgrade pip
   python3.12 -m pip install '.[dev]'
   ```

2. Run quality checks locally:

   ```bash
   black --check .
   flake8 .
   python3.12 tests/integration/check_pymodbus.py
   pytest --maxfail=1 --disable-warnings -q
   bash docker/test_install_uninstall.sh
   ```

3. Reproduce the GitHub Actions pipeline with [act](https://github.com/nektos/act):

   ```bash
   act -j ci
   # On Apple silicon you may need:
   act -j ci --container-architecture linux/amd64
   ```

4. See [CONTRIBUTING.md](../CONTRIBUTING.md) for additional guidelines.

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

The install integration test requires a successful Modbus poll and checks the
published D-Bus power readings against the simulator (AC: 5800 W, DC: 6200 W).
CI also runs a separate TCP compatibility test with the installed PyModbus library,
outside the pytest process that uses unit-test stubs. It checks client creation,
register reads, scaling, range reads, and Modbus exception handling against a
small server implemented with Python's standard library. The Venus container
upgrades dependencies to the newest versions allowed by `pyproject.toml` and runs
the same compatibility test before starting the driver, so an older package
preinstalled in the image cannot hide an incompatible dependency update.
CI audits installed dependencies with `pip-audit`, always cleans up the Compose
stack, and retains coverage, audit results, and failure logs for seven days.
Actions are pinned to commit SHAs and test images to digests; Dependabot checks
Actions, Python dependencies, and Compose images weekly.
