# Technical guides

**v2.0 is in development.** These guides describe the code in this checkout.

**v2.0 will support only Cerbo GX running Venus OS v3.90 or later.** Earlier Venus OS versions and other GX devices will be unsupported.

For a working GX, use the [stable v1.2.1 ZIP](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/tag/v1.2.1) and the [illustrated installation guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Install-on-Venus-OS).

## Choose the right guide

| What you want to do | Where to start |
| --- | --- |
| View PV power, phase readings and energy with v1.2.1 | [Cerbo GX](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-on-GX) · [VRM](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-in-VRM) |
| Check which settings your installed driver supports | [Compare versions](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions) |
| Investigate status, meter readings or PV strings in a development checkout | [Monitoring references](#monitoring-references) |
| Compare proposed power limits without controlling equipment | [Shadow Mode](shadow-mode.md) · [Offline simulation](ess-simulation.md) |

## Work on the driver

- [Project layout](development.md#project-layout)
- [Local workflow and CI](development.md#local-workflow)
- [Docker simulator and installation test](development.md#docker-playground)
- [Contributing](../CONTRIBUTING.md)

## Monitoring references

The following features are under development for v2.0. The stable v1.2.1 package
does not include the meter, string diagnostics, Shadow Mode or the power probe.
The monitoring driver sends no power commands to Huawei.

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

Check the installed script on the GX before using a development option. Both commands are read-only.

```sh
cd /data/dbus-huaweisun2000-pvinverter &&
sh configure.sh --help &&
sh configure.sh --show
```

Use the [stable configuration guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Configure-the-inverter) for the Modbus endpoint and PV position.
The script stores connection settings under `/Settings/HuaweiSUN2000`.
The VRM instance is stored separately under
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

## Download development sources

The `main.zip` archive contains unfinished v2.0 code. Extract it in an empty working
directory for testing. Keep it separate from the installed driver under `/data`.
For reproducible tests, record the exact Git commit or use a pinned checkout.

```sh
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/archive/refs/heads/main.zip -O dbus-huaweisun2000-pvinverter-main.zip
unzip dbus-huaweisun2000-pvinverter-main.zip
```
