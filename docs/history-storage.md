# History recovery and storage diagnostics

[Technical guides](README.md)

The [Smart Meter](smart-meter.md) and [PV diagnostics](pv-diagnostics.md) keep separate files in `/data`. They share one background writer. Shadow recordings are separate.

## Restart and recovery

After discovering the inverter, the driver reads the enabled histories in sequence on the device worker. GLib continues to handle signals and settings changes. The PV service registers only after this step completes. The driver limits each file to 256 KiB and checks the format, values and device identity before using the data. New snapshots carry a CRC32 checksum for accidental corruption. Existing version 1 files without a checksum remain readable.

If the main file is missing or unreadable, the driver checks the adjacent `.bak` file. A valid, matching copy restores the in-memory state and queues a repair. A different source in the main file starts a new history without consulting an older mirror. With no usable copy the driver starts with empty history. Check the driver log for rejected files and recovery messages.

Each write replaces the main file first, then its mirror. Each replacement uses a temporary file in the same directory, a file sync and an atomic rename. The writer syncs the directory after both replacements. The mirror normally holds the same data and may lag after an interrupted write. Both files share the same storage device.

## While running

The GLib thread freezes each snapshot in memory. One worker handles file writes, separate from Modbus reads. Each history can have one pending snapshot. A newer snapshot replaces the pending data while an in-flight write retains its own bytes. If a write fails, the worker retries after 5, 10, 20, 40, 80, 160 and then 300 seconds, repeating at 300 seconds until success. New samples preserve the retry deadline. The other file can still be saved during this wait.

Pending changes can be lost if power fails or the service exits before the disk recovers. A failed midnight save followed by a restart can leave a partial day. Check the following read-only paths under `/Diagnostics/Storage/` on the PV service. The watchdog refreshes them once per second. Counters reset when the process starts.

| Path suffix | Meaning |
| --- | --- |
| `State` | `idle`, `saving`, `slow` when pending for at least one second, or `retrying` after an outstanding failure |
| `Pending` | Number of files awaiting completion, including the current write, from 0 to 2 |
| `OldestPendingSeconds` | Age of the oldest outstanding write in seconds |
| `Failures` | Total failed write attempts |
| `Coalesced` | Updates merged into an existing pending entry |
| `BackupRecoveries` | Histories loaded from their mirror at startup |
| `LastWriteMs` | Duration of the most recent completed write attempt, including failed attempts |
| `WatchdogLagMs` | Time beyond the one-second interval on the most recent watchdog tick |

If `Failures` keeps rising, check free space and write access on `/data`. After fixing the cause, wait for `State` to return to `idle` and `Pending` to reach zero before restarting. The cumulative failure count remains visible.

## Shutdown

SIGTERM, SIGINT and settings changes that require a restart follow the same shutdown path. The service stops dispatching polls, ignores late replies and cancels queued work. The device worker owns the connection through its final disconnect. The main thread waits up to five seconds for that worker. If a library call is still blocked, the driver logs a timeout and allows the process to exit. Only the worker can close the live socket while the process runs.

The writer then gets up to two seconds to finish pending work, bypassing retry delays. A failed final save or timeout produces a log entry. These two waits have separate budgets. The driver removes GLib sources and closes the settings bus. An uncaught failure in a managed callback leaves the main loop and the process exits with status 1.
