# Technical guides

For a GX installation, start with the [illustrated guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki).
Use the instructions in the same checkout as the driver when working on code.

- [Project layout](development.md#project-layout)
- [Local workflow and CI](development.md#local-workflow)
- [Docker simulator and installation test](development.md#docker-playground)
- [Contributing](../CONTRIBUTING.md)

## Monitoring references

These references track this checkout. The [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) distinguishes released features from PR previews.

- [Guarded driver updates and recovery](driver-update.md)
- [Status codes and communication failures](inverter-status.md)
- [Smart Meter modes, displays and D-Bus paths](smart-meter.md)
- [PV strings, alarm history and monitoring thresholds](pv-diagnostics.md)
- [History recovery and storage diagnostics](history-storage.md)
- [Shadow Mode and Victron sources](shadow-mode.md)
- [Capture, replay and daily comparisons](shadow-replay.md)
- [Read-only power probe and local HTML preview](power-diagnostics.md)

## Offline tools and development

Start with [development and tests](development.md). Run commands from the repository root.
Keep private recordings and generated reports outside the checkout. Only isolated
tests expose simulated writable limits. None of these experiments enables inverter control in the installed driver.

| Task | Guide |
| --- | --- |
| Simulate limits and calibrate responses | [ESS simulation](ess-simulation.md) · [Saved-data checks](offline-checks.md) |
| Prepare the private bus, controller and shell helpers | [Venus controller lab](venus-controller.md) |
| Study delays, recovery and timing | [Smart Dongle](smart-dongle.md) · [Timed ESS](timed-ess.md) · [Write budget](write-budget.md) |
| Model source changes and emergency recovery | [Site faults](site-faults.md) |
| Compare AC placement, reserve policies and recorded periods | [House model](house-model.md) |
| Compare inventories and plan rollback | [Venus OS upgrades](venus-upgrade.md) |
| Check current quality gates or historical results | [Coverage and mutations](development.md#driver-coverage-and-mutation-tests) · [Validation archive](validation-history.md) |

## Runtime settings

Use [configure.sh](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Configure-the-inverter) on the GX. The script stores
connection settings under `/Settings/HuaweiSUN2000`. Inspect them with `dbus-spy`
or `sh configure.sh --show`. The VRM instance is stored separately under
`/Settings/Devices/HuaweiSUN2000/ClassAndVrmInstance`.

For a development process, `DBUS_HUAWEISUN2000_LOGLEVEL` changes logging.
The simulator uses `DBUS_HUAWEISUN2000_MODBUS_HOST`,
`DBUS_HUAWEISUN2000_MODBUS_PORT` and `DBUS_HUAWEISUN2000_MODBUS_UNIT`.
`DBUS_HUAWEISUN2000_PHASE_TYPE` selects `single-phase` or `three-phase`
when automatic detection is insufficient.

On a development GX shell with dependencies installed and the supervised driver stopped,
start one foreground process from the checkout with:

```sh
PYTHONPATH="$PWD/src" python3 -m dbus_huaweisun2000_pvinverter
```

Use a release ZIP for the normal installation. For source testing you can copy
the checkout to an unused working directory over SCP or download the main branch
into an empty directory. The branch archive extracts a folder with a `-main` suffix.

```sh
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/archive/refs/heads/main.zip -O dbus-huaweisun2000-pvinverter-main.zip
unzip dbus-huaweisun2000-pvinverter-main.zip
```
