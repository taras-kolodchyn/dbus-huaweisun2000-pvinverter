# Inverter status and communication

**v2.0 · In development · Cerbo GX only · Venus OS v3.90+** · [Technical guides](README.md) · [Version comparison](https://github.com/taras-kolodchyn/dbus-huaweisun2000-pvinverter/wiki/Driver-versions)

The driver reads [Huawei device status](https://www.photovoltaikforum.com/core/file-download/318530/#page=21) with the live measurements. If the extended block is unsupported, it tries the original power range and a separate status read. The driver exposes the raw value at `/Diagnostics/DeviceStatus` and a description at `/Status`.

The following mapping to [Victron PV inverter codes](https://github.com/victronenergy/venus/wiki/dbus#pv-inverters) is a driver convention. Both `/StatusCode` and the existing `/Ac/StatusCode` use it.

| Huawei state | Victron code |
| --- | --- |
| Starting | 0 |
| Running, including limited output and self-derating | 7 |
| Standby or a non-fault shutdown | 8 |
| Fault, OVGR, communication shutdown or rapid cutoff | 10 |
| Unavailable register, unknown state or no equivalent | 99 |

Before the first status reply and after a connection failure the numeric status paths are invalid. Check `/Connected` to distinguish a lost GX connection from a reported inverter shutdown. For example, both normal on-grid operation (512) and power-limited operation (513) map to 7.

## Measurement freshness

The PV service starts with `/Connected = 0` and unknown live readings. The first successful poll publishes the data and sets `/Connected = 1` in the same batch. A measured zero is valid. A missing live field becomes invalid, even when other fields are available. A failed string refresh also invalidates the PV voltage and current derived from that block.

### Invalid measurements

The driver checks signed measurements against both reserved endpoints and unsigned measurements against the all-ones value using each register's scale. This covers block and individual reads. In particular, values `0x7fffffff` and `0x80000000` in active or DC input power invalidate the PV frame. Zero and signed readings such as `-1 W` remain valid for display. Shadow Mode applies additional generation and rating checks.

An invalid power frame keeps `/Connected = 1`, increments the read-only `/Diagnostics/InvalidSampleCount` and clears live power, readiness and Shadow estimates. The last energy counters, update index, success timestamp and latency average stay unchanged. Device status and independent Smart Meter readings remain available. The next poll uses the active interval. A verified measurement resumes normal publication. A socket or identity failure still takes the offline path and increments `/Diagnostics/FailureCount`.

An invalid phase input clears its dependent power calculation. Unavailable energy counters and their phase shares are unknown. The daily counter can use the legacy register if the real-time value is invalid.

### Disconnections

On a failed read or [poll timeout](shadow-mode.md#when-polling-stalls), the following rules apply even with Shadow Mode disabled.

| Fields | Offline behavior |
| --- | --- |
| `/Connected`, `/Status` | Show 0 and the failure reason |
| AC totals, phase power, current, voltage and frequency | Clear |
| PV, DC and yield readings, `/Ac/MaxPower`, numeric status and `/Latency` | Clear |
| Energy counters including phase and daily totals, phase count | Keep the last sample |
| Last successful update and latency average | Keep for diagnosis |

A retained daily counter can belong to the previous day during an outage. Check `/Diagnostics/LastUpdateTimestamp` before interpreting it. The [metric schema](../src/dbus_huaweisun2000_pvinverter/metrics.py) treats new measurements as live unless explicitly retained.

The client checks the transaction, protocol, unit ID, function and decoded payload size on holding-register reads. Mismatched replies invalidate the session. Configure the unit ID actually returned by the inverter, including when using unit 0.

## Discovery and reconnects

The service waits for a usable serial number and model before opening local histories or publishing the inverter. Placeholder values trigger another discovery attempt within the [startup budget](development.md#startup-and-shutdown). Discovery must complete on one TCP connection.

Within one driver run, the host, port and Modbus unit must match discovery. On a reconnect the driver clears learned block fallbacks, register caches and alarm state. It checks the serial, model and firmware again and reads the inverter maximum from 30075–30076. The first valid maximum is the reference for this run. A cached maximum expires after an hour. A failed refresh cannot extend that deadline.

A mismatch leaves the inverter offline and clears `/Ac/MaxPower` together with live power. A sample spanning two sockets is discarded. Meter and probe reads also check the socket before and after each request. The next verified session starts with fresh meter, probe and Shadow Mode state.

Check the configured endpoint and the physical device if reconnection fails. For a deliberate inverter or firmware change, stop the service and confirm the intended equipment before starting fresh discovery. Normal session bindings are in memory. [Supervised stall recovery](shadow-mode.md#supervised-recovery) also retains the previous identity in a temporary journal. The driver cannot detect a downstream swap that preserves the same TCP socket and readings. Keep a separate history backup before replacing equipment.
