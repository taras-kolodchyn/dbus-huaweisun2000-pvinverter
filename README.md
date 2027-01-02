# Huawei SUN2000 for Victron GX

[![Release](https://img.shields.io/github/v/release/taras-kolodchyn/dbus-huaweisun2000-pvinverter)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases)
[![Build Status](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml/badge.svg?branch=main)](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/actions/workflows/python-ci.yml)
![Python](https://img.shields.io/badge/python-3.12-blue.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Monitor your Huawei SUN2000 on a Cerbo GX and in the VRM Portal.
`dbus-huaweisun2000-pvinverter` reads the inverter over Modbus TCP and publishes
a native PV inverter service on Venus OS. The driver sends no power commands.

**[Illustrated setup guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki)** · [Download release ZIP](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/latest/download/dbus-huaweisun2000-pvinverter.zip) · [Troubleshooting](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Troubleshooting)

![Huawei SUN2000 on GX showing 807 W, cumulative energy and three phase readings](img/new-ui/main-ui-2.png)

*GX → Overview → Solar yield → Huawei SUN2000.* Check live AC power, accumulated
energy and phase readings. The driver reconnects automatically after a lost connection.

## Requirements

- Cerbo GX or another compatible device running Venus OS (**v3.71+**) with Python 3.12.
  Tested on Cerbo GX through v3.87. Venus OS below v3.71 is not supported.
- Huawei SUN2000 with Modbus TCP reachable from the GX. Tested with SUN2000-30KTL-M3.
- Shell access to the GX and Bash for the v1.2.1 installer.

This project now targets **GUI-v2 only**.

## Quick start

For a **new installation** on the GX, [check compatibility](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Before-you-start)
and note your Modbus host, port and unit ID. If the driver is already installed,
follow [Update and remove](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Update-and-remove) to preserve the previous version.

### 1. Install the release

The command stops if the installation directory exists. See the
[installation guide](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Install-on-Venus-OS) for the v1.2.1 checksum and manual download.

```sh
cd /data &&
mkdir dbus-huaweisun2000-pvinverter &&
cd dbus-huaweisun2000-pvinverter &&
wget https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/releases/latest/download/dbus-huaweisun2000-pvinverter.zip -O driver.zip &&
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

Open [Solar yield on GX](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-on-GX), then check the
[VRM device list](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Verify-in-VRM). If readings are missing, inspect the log.

```sh
tail -n 20 /var/log/dbus-huaweisun2000/current | tai64nlocal
```

## Documentation and support

- **Owners** · [Wiki](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki) · [Connection problems](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Troubleshooting) · [Restart, update or uninstall](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Update-and-remove)
- **Developers** · [Technical guides](docs/) · [Contributing](CONTRIBUTING.md).
  The playground pins the simulator to Modbus unit `1`.
- **Community** · [Discussions](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/discussions) · [Report an issue](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/issues)
- **Support** · [Buy Me a Coffee](https://buymeacoffee.com/taras.kolodchyn) · [PrivatBank](https://www.privat24.ua/send/h21hq)

[MIT license](LICENSE)
