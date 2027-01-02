# Huawei SUN2000 for Victron GX

[![Release](https://img.shields.io/github/v/release/taras-kolodchyn/dbus-huaweisun2000-pvinverter)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases)
[![Build Status](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml/badge.svg?branch=main)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Monitor your Huawei SUN2000 on a Cerbo GX and in the VRM Portal.
`dbus-huaweisun2000-pvinverter` reads the inverter over Modbus TCP and publishes
a native PV inverter service on Venus OS. The driver sends no power commands
and reconnects automatically after a lost connection.

Use **[v1.2.1](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/tag/v1.2.1)** for stable GX installations.

> **[v2.0 is in development](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions)** on `main`. It will support **Cerbo GX only, with Venus OS v3.90 or later**.
> Earlier Venus OS versions and other GX devices will be unsupported.

**[Illustrated guide](https://taras-kolodchyn.github.io/dbus-huaweisun2000-pvinverter/)** · [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) · [Download latest stable ZIP](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/latest/download/dbus-huaweisun2000-pvinverter.zip) · [Troubleshooting](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Troubleshooting)

![Cerbo GX showing Huawei SUN2000 at 545 W, three AC phases and AC input 2](https://raw.githubusercontent.com/wiki/taras-kolodchyn/dbus-huaweisun2000-pvinverter/assets/gx-position.png)

**Cerbo GX** · Open **Overview → Solar → Huawei SUN2000** to check AC power and
each phase. [See the GX walkthrough in the Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-on-GX).

## Requirements

The following requirements apply to **v1.2.1**.

- Cerbo GX or another compatible device running Venus OS (**v3.71+**) with Python 3.12.
  Tested on Cerbo GX through v3.87. Venus OS below v3.71 is not supported.
- Huawei SUN2000 with Modbus TCP reachable from the GX. Tested with SUN2000-30KTL-M3.
- Shell access to the GX and Bash for the v1.2.1 installer.

This project now targets **GUI-v2 only**.

For development builds that include `service/manage.py`, see [guarded driver updates and recovery](docs/driver-update.md).

## Quick start

For a **new v1.2.1 installation** on the GX, [check compatibility](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Before-you-start)
and note your Modbus host, port and unit ID. If the driver is already installed,
follow [Update and remove](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Update-and-remove) to preserve the previous version.

### 1. Install the release

The command stops if the installation directory exists. See the
[installation guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Install-on-Venus-OS) for the v1.2.1 checksum and manual download.

```sh
cd /data &&
mkdir dbus-huaweisun2000-pvinverter &&
cd dbus-huaweisun2000-pvinverter &&
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/download/v1.2.1/dbus-huaweisun2000-pvinverter.zip -O driver.zip &&
unzip -q driver.zip &&
bash install.sh
```

### 2. Configure the connection

Replace the example address, port and unit ID before running these commands.
The defaults are host `255.255.255.255`, port `502`, and unit `0`.
The service waits for a real address before polling.

```sh
cd /data/dbus-huaweisun2000-pvinverter
sh configure.sh --host 192.0.2.10 --port 502 --unit 3
sh configure.sh --show
sh restart.sh
```

[Match the PV position, phase type, device name and VRM instance](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Configure-the-inverter).

### 3. Verify the readings

Wait for the first poll, then check the service and AC power in watts.

```sh
svstat /service/dbus-huaweisun2000-pvinverter
dbus -y com.victronenergy.pvinverter.sun2000 /Ac/Power GetValue
```

![VRM Dashboard showing 697 W from the PV inverter and 667 W from solar chargers](https://raw.githubusercontent.com/wiki/taras-kolodchyn/dbus-huaweisun2000-pvinverter/assets/vrm-flow.png)

**VRM Dashboard** · In this example, **PV Inverter** supplies 697 W and **PV Charger**
supplies 667 W. Together they account for **1,364 W** of total solar power.
[Find your inverter in VRM](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-in-VRM).

If readings are missing, inspect the log.

```sh
tail -n 20 /var/log/dbus-huaweisun2000/current | tai64nlocal
```

## Documentation and support

- **Owners** · [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) · [Connection problems](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Troubleshooting) · [Restart, update or uninstall](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Update-and-remove)
- **Developers** · [v2.0 development guides](docs/) · [Read SUN2000 power limits](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Power-diagnostics#read-power-limits-without-the-driver) · [Contributing](CONTRIBUTING.md).
  The playground pins the simulator to Modbus unit `1`.
- **Community** · [Discussions](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/discussions) · [Report an issue](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/issues)
- **Support** · [PrivatBank](https://www.privat24.ua/send/h21hq)

[MIT license](LICENSE)
