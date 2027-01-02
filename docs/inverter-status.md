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

Before the first successful poll and after a connection failure the numeric status paths are invalid. Check `/Connected` to distinguish a lost GX connection from a reported inverter shutdown. For example, both normal on-grid operation (512) and power-limited operation (513) map to 7.

On a failed read or [poll timeout](shadow-mode.md#when-polling-stalls), the service sets `/Connected` to 0 and invalidates AC, per-phase, DC and yield power. Treat those readings as missing. A zero from a successful measurement has a different meaning. Cumulative energy counters are preserved. The timeout check also runs when Shadow Mode is disabled.

The client checks the transaction, protocol, unit ID, function and decoded payload size on holding-register reads. Mismatched replies invalidate the session. Configure the unit ID actually returned by the inverter, including when using unit 0.

## Discovery and reconnects

The service waits for a usable serial number and model before opening local histories or publishing the inverter. Placeholder values trigger another discovery attempt within the [startup budget](development.md#startup-and-shutdown). Discovery must complete on one TCP connection.

Within one driver run, the host, port and Modbus unit must match discovery. On a reconnect the driver clears learned block fallbacks, register caches and alarm state. It checks the serial, model and firmware again and reads the inverter maximum from 30075–30076. The first valid maximum is the reference for this run. A cached maximum expires after an hour. A failed refresh cannot extend that deadline.

A mismatch leaves the inverter offline and clears `/Ac/MaxPower` together with live power. A sample spanning two sockets is discarded. Meter and probe reads also check the socket before and after each request. The next verified session starts with fresh meter, probe and Shadow Mode state.

Check the configured endpoint and the physical device if reconnection fails. A deliberate inverter or firmware change requires fresh discovery after a driver restart. The binding is in memory. It cannot detect an invisible downstream swap that preserves the same TCP socket and readings. Keep a separate history backup before replacing equipment.
