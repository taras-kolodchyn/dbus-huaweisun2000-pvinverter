"""Synthetic PV, meter and power-probe data for the real monitoring service."""

from types import SimpleNamespace
from .bus import FakeDBus
from .service import FakeSettingsForService, SpyTimeout, m


def monitor(
    tmp_path, worker=None, *, interval=1000, health=True, writer=None, post=None
):

    settings = FakeSettingsForService()
    settings.values.update(
        update_time_ms=interval, smart_meter=1, power_probe=1, shadow_mode=1
    )
    reads = []

    def read(address, *, quantity, retries, retry_delay):
        reads.append((address, quantity, retries, retry_delay))
        if address == 37100:
            payload = bytearray(78)
            payload[1] = payload[51] = payload[77] = 1
            return bytes(payload)
        return b"\x03\xe8"

    def sample():
        reads.append("pv")
        return {
            "/Ac/Power": 14000,
            "/Ac/MaxPower": 30000,
            "/Ac/NumberOfPhases": 3,
            "/Diagnostics/DeviceStatus": 512,
        }

    device = SimpleNamespace(
        getData=sample,
        invSun2000=SimpleNamespace(read_range=read),
        enable_diagnostics=lambda **kw: None,
        diagnostic_sample=None,
        discard_sample=lambda: None,
    )
    timer = SpyTimeout()
    service = m.DbusSun2000Service(
        "test.contract",
        settings,
        m._build_dbus_paths(),
        device,
        timeout_add=timer.add,
        read_executor=worker,
        post=post,
        writer=writer,
        service_factory=FakeDBus,
        monitor=(
            m.pv_diagnostics.Monitor(
                {"alarms": True},
                source="offline",
                path=tmp_path / "health.json",
                writer=writer,
            )
            if health
            else None
        ),
    )
    return service, device, reads, timer
