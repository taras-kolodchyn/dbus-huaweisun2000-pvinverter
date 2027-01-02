"""Venus service polling behavior."""

import logging
import types
import pytest
from driver_lab.bus import FakeDBus
from driver_lab.service import (
    FakeConnectorForService,
    FakeConnectorWithStatus,
    FakeSettingsForService,
    SequencedConnector,
    SpyTimeout,
    build_service,
    m,
)


def test_update_writes_and_increments_index():
    svc, conn = build_service()
    p = svc._dbusservice.paths
    old = p["/UpdateIndex"]
    svc._update()
    assert p["/Ac/Power"] == 100
    assert p["/Ac/Current"] == 5
    assert p["/UpdateIndex"] == (old + 1) % 256
    assert conn.calls >= 1


def test_update_success_populates_diagnostics():
    svc, _ = build_service()
    p = svc._dbusservice.paths

    assert svc._update() is False

    assert p["/Diagnostics/PollingMode"] == "active"
    assert p["/Diagnostics/SuccessCount"] == 1
    assert p["/Diagnostics/FailureCount"] == 0
    assert p["/Diagnostics/ConsecutiveFailures"] == 0
    assert isinstance(p["/Diagnostics/LatencyAverage"], (int, float))
    assert isinstance(p["/Diagnostics/LastUpdateTimestamp"], float)
    assert p["/Diagnostics/LatencyAverage"] == p["/Latency"]


def test_multiple_updates_wrap_beyond_255():
    svc, _ = build_service()
    p = svc._dbusservice.paths
    for _ in range(254):
        svc._update()
    svc._update()  # -> 255
    assert p["/UpdateIndex"] == 255
    svc._update()  # -> 0
    assert p["/UpdateIndex"] == 0
    svc._update()  # -> 1
    assert p["/UpdateIndex"] == 1


def test_update_does_not_increment_on_exception():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeDBus,
        timeout_add=spy.add,
    )
    p = svc._dbusservice.paths
    before = p["/UpdateIndex"]
    assert svc._update() is False
    assert p["/UpdateIndex"] == before


def test_update_with_status_message_sets_status_and_latency():
    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Status": {"initial": ""},
        },
        data_connector=FakeConnectorWithStatus(),
        service_factory=FakeDBus,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    assert p["/Status"] == ""
    svc._update()
    assert p["/Status"] == "All good"
    assert p["/Connected"] == 1
    assert isinstance(p["/Latency"], (int, float))


def test_update_success_avoids_info_log_spam(caplog):
    svc, _ = build_service()

    with caplog.at_level(logging.INFO, logger=m.LOG.name):
        assert svc._update() is False

    assert not [record for record in caplog.records if record.levelno == logging.INFO]


def test_update_handles_none_data_and_disarms_connection():
    class NoneConnector:
        def getData(self):
            return None

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=NoneConnector(),
        service_factory=FakeDBus,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    before = p["/UpdateIndex"]
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert svc._update() is False
    assert p["/UpdateIndex"] == before
    assert p["/Connected"] == 0
    assert p["/Status"].startswith("Update failed")
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 1
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"


def test_update_failure_logs_warning_with_backoff(caplog):
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeDBus,
        timeout_add=lambda ms, func: True,
    )

    with caplog.at_level(logging.WARNING, logger=m.LOG.name):
        assert svc._update() is False

    warnings = [
        record.message for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert any("Update failed for test.service" in message for message in warnings)
    assert any("retry in" in message for message in warnings)


def test_update_reschedules_after_completion():
    spy = SpyTimeout()
    svc, _ = build_service(timeout_impl=spy.add)

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert len(spy.calls) == 2


def test_update_failure_reschedules_with_exponential_backoff():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeDBus,
        timeout_add=spy.add,
    )

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"
    assert svc._update() is False
    assert spy.calls[-1] == (10000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"


def test_update_failure_populates_diagnostics():
    class RaisingConnector:
        def getData(self):
            raise RuntimeError("boom")

    settings = FakeSettingsForService()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={"/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]}},
        data_connector=RaisingConnector(),
        service_factory=FakeDBus,
        timeout_add=lambda ms, func: True,
    )

    p = svc._dbusservice.paths
    assert svc._update() is False

    assert p["/Diagnostics/PollingMode"] == "offline"
    assert p["/Diagnostics/SuccessCount"] == 0
    assert p["/Diagnostics/FailureCount"] == 1
    assert p["/Diagnostics/ConsecutiveFailures"] == 1
    assert p["/Diagnostics/LatencyAverage"] is None
    assert p["/Diagnostics/LastUpdateTimestamp"] is None


def test_update_success_recovers_from_offline_polling():
    class FlakyConnector:
        def __init__(self):
            self.calls = 0

        def getData(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            return {"/Ac/Power": 200, "/Ac/Current": 1}

    settings = FakeSettingsForService()
    spy = SpyTimeout()
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
        },
        data_connector=FlakyConnector(),
        service_factory=FakeDBus,
        timeout_add=spy.add,
    )

    assert svc._update() is False
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "offline"
    assert spy.calls[-1] == (5000, svc._update)

    assert svc._update() is False
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "active"
    assert svc._dbusservice.paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert spy.calls[-1] == (1000, svc._update)


def test_update_diagnostics_tracks_rolling_latency_average(monkeypatch):
    svc, connector = build_service()
    p = svc._dbusservice.paths
    ticks = iter((1, 1.1, 2, 2.2, 3, 3.3, 4))
    from driver_lab.venus import poll_cycle
    from dbus_huaweisun2000_pvinverter import publication

    clock = types.SimpleNamespace(monotonic=lambda: next(ticks), time=lambda: 123.0)
    monkeypatch.setattr(poll_cycle, "time", clock)
    monkeypatch.setattr(publication, "time", clock)
    for _ in range(3):
        svc._update()
    connector.getData = lambda: None
    svc._update()

    assert p["/Diagnostics/PollingMode"] == "offline"
    assert p["/Diagnostics/SuccessCount"] == 3
    assert p["/Diagnostics/FailureCount"] == 1
    assert p["/Diagnostics/ConsecutiveFailures"] == 1
    assert p["/Diagnostics/LatencyAverage"] == 200.0
    assert p["/Diagnostics/LastUpdateTimestamp"] == 123.0


def test_update_enters_idle_polling_after_consecutive_low_power_samples():
    settings = FakeSettingsForService()
    spy = SpyTimeout()
    connector = SequencedConnector(
        [
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
        ]
    )
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Dc/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Yield/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=connector,
        service_factory=FakeDBus,
        timeout_add=spy.add,
    )

    assert spy.calls == [(1000, svc._update)]
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._update() is False
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._update() is False
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "idle"


def test_update_returns_to_active_polling_after_power_recovers():
    settings = FakeSettingsForService()
    spy = SpyTimeout()
    connector = SequencedConnector(
        [
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {"/Ac/Power": 0, "/Ac/Current": 0, "/Dc/Power": 0, "/Yield/Power": 0},
            {
                "/Ac/Power": 200,
                "/Ac/Current": 1,
                "/Dc/Power": 250,
                "/Yield/Power": 250,
            },
        ]
    )
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths={
            "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
            "/Dc/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
            "/Yield/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        },
        data_connector=connector,
        service_factory=FakeDBus,
        timeout_add=spy.add,
    )

    svc._update()
    svc._update()
    svc._update()
    assert spy.calls[-1] == (5000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "idle"

    svc._update()
    assert spy.calls[-1] == (1000, svc._update)
    assert svc._dbusservice.paths["/Diagnostics/PollingMode"] == "active"
    svc._update()
    assert spy.calls[-1] == (1000, svc._update)


def test_interrupted_pv_batch_retries_once_and_does_not_report_success():
    class InterruptedService(FakeDBus):
        broken = True

        def __exit__(self, *args):
            if self.broken:
                raise RuntimeError("D-Bus flush failed")

    timer = SpyTimeout()
    connector = FakeConnectorForService()
    service = m.DbusSun2000Service(
        "test.pv",
        FakeSettingsForService(),
        m._build_dbus_paths(),
        connector,
        service_factory=InterruptedService,
        timeout_add=timer.add,
    )
    assert timer.func() is False
    assert timer.called == 2
    assert timer.ms == 5000
    assert service._dbusservice.paths["/UpdateIndex"] == 0
    service._dbusservice.broken = False
    assert timer.func() is False
    assert timer.called == 3
    assert timer.ms == 1000
    paths = service._dbusservice.paths
    assert paths["/UpdateIndex"] == 1
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/SuccessCount"] == 1
    assert paths["/Diagnostics/FailureCount"] == 1
    assert paths["/Diagnostics/ConsecutiveFailures"] == 0
    assert paths["/Ac/Power"] == 100


def test_idle_requires_three_fresh_samples_strictly_below_threshold():
    timer = SpyTimeout()
    service, connector = build_service(timer.add)
    for watts, interval in [
        (0, 1000),
        (20, 1000),
        (-50, 1000),
        (1, 1000),
        (0, 1000),
        (49, 5000),
        (50, 1000),
    ]:
        connector.getData = lambda: {"/Ac/Power": watts}
        service._update()
        assert timer.ms == interval


def test_malformed_power_does_not_confirm_idle_or_slow_retry():
    timer = SpyTimeout()
    service, connector = build_service(timeout_impl=timer.add)
    connector.getData = lambda: {"/Ac/Power": "invalid"}
    for _ in range(4):
        service._update()
        assert timer.ms == 1000
        assert service._dbusservice.paths["/Diagnostics/PollingMode"] == "active"


def test_boolean_ac_sample_does_not_enable_idle_polling():
    from dbus_huaweisun2000_pvinverter.polling import idle_sample

    assert not idle_sample({"/Ac/Power": True})


@pytest.mark.parametrize("failure", ["missing", "offline"])
def test_live_telemetry_cannot_carry_over_into_partial_or_failed_reads(
    failure, tmp_path
):
    from driver_lab.monitoring import monitor

    service, device, _, timer = monitor(tmp_path, health=False)
    paths = service._dbusservice.paths
    counters = {
        f"/Ac/{prefix}Energy/{period}": 87.5
        for prefix in ("", "L1/", "L2/", "L3/")
        for period in ("Forward", "Today")
    }
    retained = {**counters, "/Ac/NumberOfPhases": 3}
    live = {
        path: 5
        for path in paths
        if path.startswith(("/Ac/", "/Dc/", "/Pv/", "/Yield/")) and path not in retained
    }
    sample = {**live, **retained, "/StatusCode": 5, "/Diagnostics/DeviceStatus": 512}
    device.getData = lambda: sample
    timer.func()
    assert all(paths[k] == v for k, v in sample.items())
    sample = None if failure == "offline" else {"/Ac/Power": 0}
    timer.func()
    assert paths["/Connected"] == int(failure == "missing")
    assert paths["/Ac/Power"] == (0 if sample else None)
    for path in (*live, "/StatusCode", "/Diagnostics/DeviceStatus"):
        if path != "/Ac/Power":
            assert paths[path] is None, path
    assert all(paths[k] == v for k, v in retained.items())
    if failure == "offline":
        assert paths["/Latency"] is None
        assert paths["/Diagnostics/LastUpdateTimestamp"] is not None
    sample = {"/Ac/L1/Voltage": 229.5, "/Pv/I": 0, "/Ac/Power": 30}
    timer.func()
    assert paths["/Connected"] == 1
    assert paths["/Ac/L1/Voltage"] == 229.5 and paths["/Pv/I"] == 0
    assert paths["/Ac/L2/Voltage"] is None
    assert paths["/Ac/Energy/Forward"] == 87.5


def test_connector_metadata_never_creates_public_dbus_paths():
    service, device = build_service()
    device.getData = lambda: {"/Ac/Power": 11, "status_message": "ready", "/Extra": 3}
    service._update()
    paths = service._dbusservice.paths
    assert paths["/Ac/Power"] == 11
    assert "/Extra" not in paths and "status_message" not in paths
    assert "/Ac/L2/Voltage" not in paths


def test_invalid_frame_revokes_before_meter_and_does_not_poll_probe(tmp_path):
    from driver_lab.monitoring import monitor
    from driver_lab.clock import VirtualWorker

    worker = VirtualWorker()
    with worker.install():
        service, device, reads, timer = monitor(tmp_path, worker)
        paths = service._dbusservice.paths
        timer.func()
        worker.drain()
        assert paths["/Diagnostics/Shadow/Total/Limit"] == 14000
        assert paths["/Diagnostics/PowerReadiness/R40125/Value"] == 100
        reads.clear()
        device.getData = lambda: {"/Ac/Power": 2**31 - 1, "/Ac/MaxPower": 30000}
        timer.func()
        late = worker.respond()
        assert worker.work and not reads
        assert paths["/Diagnostics/Shadow/State"] == "invalid-power"
        assert paths["/Diagnostics/Shadow/Total/Limit"] is None
        assert paths["/Diagnostics/PowerReadiness/R40125/Value"] is None
        late()
        worker.drain()
        assert paths["/Diagnostics/InvalidSampleCount"] == 1
        assert paths["/Diagnostics/SuccessCount"] == 1
        assert paths["/Diagnostics/FailureCount"] == 0
        assert not reads and timer.ms > 0


def test_probe_publication_failure_does_not_stall_invalid_sample(
    tmp_path, monkeypatch, caplog
):
    from driver_lab.monitoring import monitor

    service, device, reads, timer = monitor(tmp_path)
    device.getData = lambda: {"/Ac/Power": None}

    def broken(row):
        raise OSError("D-Bus unavailable")

    monkeypatch.setattr(service.diagnostics, "probe_result", broken)
    before = timer.called
    timer.func()
    assert "Could not clear power readiness" in caplog.text
    assert timer.called == before + 1
    assert reads == [(37100, 39, 1, 0)]


def test_idle_filter_rejects_unconvertible_types():
    from dbus_huaweisun2000_pvinverter.polling import idle_sample

    assert not idle_sample({"/Ac/Power": [], "/Dc/Power": "invalid"})
