# Venus OS upgrade inventory

[Technical guides](README.md) · [Private lab setup and shell helpers](venus-controller.md)

> **v2.0 will support only Cerbo GX running Venus OS v3.90 or later.** Earlier Venus OS versions and other GX devices will be unsupported. The v3.87 baseline and v3.90-beta22 lab results below document a migration experiment. They do not expand the supported versions.

[venus_preflight.py](../tools/venus_preflight.py) processes saved files only. Compare a before/after pair from the same site or run a partial check on an extended recording.

```bash
python3 -IS tools/venus_preflight.py --shadow day.jsonl.gz
python3 -IS tools/venus_preflight.py --snapshot after.json --before before.json
```

The optional one-shot [inventory exporter](../tools/venus_snapshot.py) is separate from the driver. On a GX with the tools and extended Shadow Mode installed, `python3 -B tools/venus_snapshot.py --local-gx` prints one JSON snapshot using local file reads and D-Bus discovery and GetValue. It makes no Modbus requests and changes no settings. Save each snapshot separately outside the repository. Use `--driver-dir` if the tools and installed driver have different roots.

The report checks the v3.87 baseline or v3.90-beta22 with hub4control 1.4.6, startup entry, service link, monitoring-only interface, GX fields, AC inputs, ESS, DVCC, three Quattros, 16 battery modules, two MPPTs, Huawei and meter evidence. Site-specific Dynamic ESS expectations are 72.96 kWh and 14/16 kW. Vaillant needs a uniquely identified EEBUS device with a connection flag. Missing identifiers, package metadata or inventory fields remain unknown. A Shadow file supplies interval coverage and a check of the final sample only. It cannot confirm installed firmware, autostart or EEBUS. Review changes and regressions even if monitoring passes. A snapshot cannot prove successful reboot, active control, electrical safety or fallback.

## Prepare and compare a v3.87 → v3.90-beta22 migration

This procedure is specific to the site above. The [offline report](../tools/venus_upgrade.py) has no device connection, firmware installer, settings writer or automatic rollback. **Keep the existing GX installation running until the 42019 trial has ended, register restoration has been verified and the completed Shadow recording has been copied off the device.** The tool cannot verify these tasks.

1. **Run the isolated lab on the workstation.** Use the [verified controller files and offline Docker function](venus-controller.md#test-with-the-victron-venus-os-390-controller). In a copy of `run_pv_controller`, change the script name to [check_venus_upgrade.py](../tests/integration/check_venus_upgrade.py) and name the function `run_upgrade_lab`. Keep the network disabled and both mounts read-only.

   ```bash
   work=$(mktemp -d)
   run_upgrade_lab > "$work/lab.json" &&
     python3 -IS tools/venus_upgrade.py --lab "$work/lab.json"
   ```

   The lab checks Ukrainian and English Virtual Indicators and runs hub4control 1.4.6 against four synthetic sites on private buses. Monitoring on AC-In 2 must expose no limit path and receive zero calls. The simulated writable adapter must receive 8,950 W first in Total on AC-In 2 and AC-Out, and 5,950 W in Per Phase on AC-Out. The check includes sender PID, Double arguments, readback and modeled register recovery within 60 virtual seconds. A successful lab alone leaves overall monitoring `incomplete`.

2. **Collect a baseline only in an approved maintenance window.** Confirm local console access, the installed driver revision, a separate backup of any customizations including the Vaillant fix, and a way back to v3.87. Keep tools and their matching `src` tree separate from the installed driver. On the GX, point `--driver-dir` at that installation. Wait for synchronized time, stable grid operation and fresh extended Shadow data.

   ```bash
   python3 -B tools/venus_snapshot.py --local-gx \
     --driver-dir /data/dbus-huaweisun2000-pvinverter --backup-dir /data/venus-before
   ```

   Copy the **whole** new directory to `$work/before` off-device. Use a private, persistent location for long-term storage. The [bundle](../tools/venus_backup.py) contains the snapshot, 15 selected settings (including the Modbus host, instances, language and timezone), Smart Meter history and a SHA-256 manifest. The directory is created with mode 0700 and files with 0600. Existing directories are refused. The manifest detects corruption. Keep the unencrypted bundle outside Git and PRs. It can contain device identifiers. Back up other GX configuration, driver files and credentials separately.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --lab "$work/lab.json"
   ```

   Check `stages.before` and `lab` separately. Resolve missing or failed checks before proceeding. Missing `after` is expected at this stage. A missing device fingerprint, unreadable setting or unavailable Vaillant connection needs independent verification. No step installs firmware.

3. **Verify a separately authorized update.** After reboot and stabilization, repeat the GX export with a fresh directory and copy it to `$work/after`. Run on the workstation.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --after "$work/after" \
     --lab "$work/lab.json" > "$work/comparison.json"
   ```

   Inspect `monitoring`, `regressions`, `lost_paths`, `missing_shadow`, `changed_fields` and `changed_settings`. The checks compare the same GX across distinct boots, driver files, direct D-Bus availability, Shadow telemetry, ESS and meter history. Firmware and package changes appear in the report. Review the actual values locally in the private copies. Repeat a capture in a new directory if two meter polls straddled the snapshot. Check for a connected Vaillant EEBUS device and verify fresh readings manually. Confirm today's totals, phase signs (+ import, − export) and updates in both GUI and VRM after leaving Remote Console. D-Bus channel flags cannot prove client rendering or message delivery.

4. **Plan for rollback.** On regression preserve diagnostics and keep inverter control disabled. Follow [Victron's Cerbo GX firmware instructions](https://www.victronenergy.com/media/pg/Cerbo_GX/en/firmware-updates.html). Confirm the stored backup actually contains v3.87 before selecting it. If unavailable, prepare the correct v3.87 image for the exact GX model and follow the manual SD/USB procedure. Settings may need recovery. Collect a new snapshot after rollback and compare with the original baseline.

   ```bash
   python3 -IS tools/venus_upgrade.py --before "$work/before" --after "$work/after" \
     --rollback "$work/rollback" --lab "$work/lab.json"
   ```

   Omit `--after` if that boot was inaccessible. Inspect `stages.rollback` independently. A successful rollback preserves earlier failures in the report. Review any settings or history recovery manually to avoid overwriting newer meter readings. A zero exit code means the report was generated. Even a monitoring pass leaves `control_authorized` and `automatic_upgrade` false.
