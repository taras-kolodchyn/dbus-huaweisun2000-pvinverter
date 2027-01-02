# Guarded driver updates and recovery

[Technical guides](README.md) · [History storage](history-storage.md)

This procedure applies to a trusted unpacked development build containing `service/manage.py`. It updates an existing, supervised installation with one connected inverter. The published v1.2.1 package predates this helper.

## Prepare

Keep an independent backup of the installation and history. Verify the candidate separately before running any of its code. Extract it to its own directory, outside the live installation. Keep enough free space for a staged copy and history backups. Avoid updates during scheduled tests, captures, equipment changes or settings edits.

Use the installed service name as the directory name under `/data`. The example assumes a candidate at `/data/huawei-candidate`. Run the helper **from the candidate** and pass the live installation as the target.

```sh
python3 -IB /data/huawei-candidate/service/manage.py update /data/dbus-huaweisun2000-pvinverter
```

The helper checks the service link and supervisor, then reads `/Serial` and `/Connected` on the PV service. It requires a connected device with a known serial. It stages the run scripts and driver Python sources and checks Python syntax before requesting shutdown. It leaves Venus settings, startup entries, tools and unrelated files outside the driver package in place. It has no Modbus client and only uses D-Bus GetValue.

## Verification and rollback

1. The helper requests shutdown and waits up to 15 seconds for a confirmed stopped process. An unknown status or a timeout prevents replacement. Check `svstat` before retrying if a stop request is still pending.
2. After shutdown it saves the managed scripts and the Smart Meter and health history files, including their backups. It records the pending update under `.driver-update` and retains the old Python package there during activation.
3. It allows 30 seconds for startup, then up to 360 seconds for two connected observations with the original serial, an unchanged supervised PID and a changing `/UpdateIndex`. This allows for discovery and long polling intervals. Successful verification removes the temporary rollback data.
4. A failed candidate triggers a verified stop and restoration of the previous files and histories. The helper restarts the old driver and checks for fresh readings. A failed update exits with an error even when rollback succeeds. If shutdown cannot be confirmed it leaves the journal for recovery.

## Interrupted update

If the helper was killed during activation, the new boot script checks for pending recovery before normal installation. On a running system with a pending journal, use its saved helper. Do not manually delete the journal.

```sh
root=/data/dbus-huaweisun2000-pvinverter
python3 -IB "$root/.driver-update/recover.py" recover "$root"
```

Recovery can be retried. It restores the previous version and restarts it if the service is registered. Verify `/Connected`, the inverter serial and changes to `/UpdateIndex` after manual recovery. The journal cannot recover a damaged filesystem. A clean installation uses `install.sh` and checks supervisor startup only, since the Modbus host may still need configuration.
