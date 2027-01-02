"""Run the actual service with a virtual GLib clock and controlled FC03 completions."""

from concurrent.futures import Future
from types import SimpleNamespace

import pytest

from driver_lab.monitoring import monitor
from driver_lab.clock import VirtualClock, VirtualWorker


@pytest.fixture
def rig(tmp_path):
    worker = VirtualWorker()
    with VirtualClock().install() as clock, worker.install():
        svc, _, reads, timers = monitor(tmp_path, worker)
        svc.diagnostics.meter._clock = svc.diagnostics.probe.clock = clock.monotonic
        yield SimpleNamespace(
            service=svc,
            timers=timers,
            paths=svc._dbusservice.paths,
            reads=reads,
            clock=clock,
            work=worker.work,
            respond=worker.respond,
            drain=worker.drain,
        )


def start(rig):
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] == 14000
    assert len(rig.timers.calls) == 3  # repeating watchdog and two one-shot polls
    ms, callback = rig.timers.calls[0]
    assert 0 < ms <= 1000
    return callback


@pytest.mark.parametrize("seconds", [15, 30, 60, 300])
@pytest.mark.parametrize("stage", ["pv", "meter", "probe"])
def test_expiry_during_each_stage_rejects_late_results_without_overlapping(
    rig, seconds, stage
):
    tick = start(rig)
    paths = rig.paths
    rig.clock.now += 6
    rig.timers.func()
    for _ in range(("pv", "meter", "probe").index(stage)):
        rig.respond()
    rig.clock.now += seconds
    reads = rig.reads.copy()
    for _ in range(3):
        assert tick() is True
        rig.service._update()
    assert len(rig.work) == 1 and rig.reads == reads
    assert paths["/Connected"] == 0
    assert paths["/Diagnostics/Shadow/State"] == "stale"
    assert paths["/Diagnostics/Shadow/Victron/State"] == "inverter-lost"
    assert paths["/Diagnostics/SmartMeter/Power"] is None
    assert paths["/Diagnostics/PowerReadiness/R40125/Value"] is None
    assert paths["/Diagnostics/FailureCount"] == 1
    for key in ("Total", "PerPhase", "Victron"):
        assert paths[f"/Diagnostics/Shadow/{key}/Limit"] is None
    rig.respond()
    assert not rig.work
    assert paths["/Connected"] == 0
    assert paths["/Diagnostics/Shadow/Total/Limit"] is None
    assert paths["/Diagnostics/FailureCount"] == 1
    assert rig.timers.ms == 5000
    rig.clock.now += 5
    rig.timers.func()
    rig.drain()
    assert paths["/Connected"] == 1
    assert paths["/Diagnostics/Shadow/Total/Limit"] == 14000
    assert paths["/Diagnostics/PowerReadiness/R40125/Value"] == 100
    assert "/Ac/PowerLimit" not in paths


def test_age_is_inclusive_and_returning_late_before_tick_cannot_publish(rig):
    tick = start(rig)
    rig.clock.now += 12
    assert tick()
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] == 14000
    rig.timers.func()
    rig.clock.now += 12.01
    rig.respond()
    assert rig.paths["/Diagnostics/SuccessCount"] == 1
    assert rig.paths["/Connected"] == 0 and not rig.work


def test_late_first_read_and_rewound_clock_are_never_fresh(rig):
    rig.timers.func()
    rig.clock.now -= 1
    rig.respond()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Diagnostics/SuccessCount"] == 0
    assert not rig.work


def test_new_pv_cannot_renew_an_old_pair_or_meter_while_meter_is_busy(rig):
    tick = start(rig)
    rig.clock.now += 9
    rig.timers.func()
    rig.respond()
    rig.clock.now += 4
    tick()
    assert rig.paths["/Connected"] == 1
    assert rig.paths["/Diagnostics/SmartMeter/Power"] is None
    assert rig.paths["/Diagnostics/Shadow/State"] == "stale"
    assert rig.paths["/Diagnostics/Shadow/PerPhase/Limit"] is None
    rig.drain()
    assert rig.paths["/Diagnostics/Shadow/PairIssue"] == "pair-skew"


def test_first_timeout_drops_queued_probe_and_meter_state_before_retry(rig):
    tick = start(rig)
    rig.clock.now += 6
    rig.timers.func()
    rig.respond()
    rig.clock.now += 13
    tick()
    rig.respond()
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Diagnostics/Shadow/State"] == "active"
    assert rig.reads[-1] == (40125, 1, 1, 0)


def test_expiration_retries_failed_dbus_flush_and_publishes_offline_health(
    rig, monkeypatch
):
    tick = start(rig)
    bus = rig.service._dbusservice
    bus.paths["/Diagnostics/Health/Temperature"] = 49
    flush = type(bus).__exit__
    failures = [False, False, True]

    def fail_once(self, *args):
        if failures and failures.pop(0):
            raise RuntimeError("lost flush")
        return flush(self, *args)

    monkeypatch.setattr(type(bus), "__exit__", fail_once)
    rig.timers.func()
    rig.clock.now += 16
    tick()
    tick()
    assert rig.paths["/Diagnostics/Health/Temperature"] is None
    assert rig.paths["/Diagnostics/SmartMeter/State"] == "inverter-offline"
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Diagnostics/FailureCount"] == 1


@pytest.mark.parametrize("interval_ms", [12000, 60000])
def test_long_configured_interval_expires_shadow_without_reporting_a_link_fault(
    rig, interval_ms
):
    from dataclasses import replace

    publisher = rig.service._cycle.publisher
    publisher.state = replace(publisher.state, interval_ms=interval_ms)
    tick = start(rig)
    rig.clock.now += 13
    tick()
    assert rig.paths["/Diagnostics/Shadow/State"] == "stale"
    assert rig.paths["/Diagnostics/FailureCount"] == 0
    assert rig.paths["/Connected"] == 1
    rig.clock.now += max(0, interval_ms / 1000 - 13)
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Diagnostics/FailureCount"] == 0


def test_missing_poll_with_a_ten_second_interval_expires_the_connection(rig):
    from dataclasses import replace

    publisher = rig.service._cycle.publisher
    publisher.state = replace(publisher.state, interval_ms=10000)
    tick = start(rig)
    rig.clock.now += 12
    tick()
    assert rig.paths["/Connected"] == 1
    rig.clock.now += 1
    tick()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/Shadow/PairIssue"] == "pv-expired"


def test_dropped_first_expiry_batch_retries_without_opening_a_second_socket(
    rig, monkeypatch
):
    tick = start(rig)
    bus = rig.service._dbusservice
    original = type(bus).__enter__
    lost = [True]

    def interrupted(self):
        if lost:
            lost.pop()
            raise RuntimeError("D-Bus unavailable")
        return original(self)

    monkeypatch.setattr(type(bus), "__enter__", interrupted)
    rig.timers.func()
    rig.clock.now += 13
    tick()
    tick()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Ac/Power"] is None
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] is None
    assert len(rig.work) == 1


def test_consecutive_timeouts_back_off_once_per_stalled_read(rig):
    tick = start(rig)
    for failure, delay in enumerate([5000, 10000, 20000, 30000], 1):
        rig.timers.func()
        rig.clock.now += 13
        tick()
        tick()
        rig.respond()
        assert rig.paths["/Diagnostics/FailureCount"] == failure
        assert rig.timers.ms == delay


def test_delayed_duplicate_completion_cannot_touch_a_new_cycle(rig):
    tick = start(rig)
    rig.timers.func()
    rig.clock.now += 30
    tick()
    late = rig.respond()
    rig.timers.func()
    late()
    assert len(rig.work) == 1
    assert rig.paths["/Connected"] == 0


def test_pv_snapshot_cannot_be_changed_during_a_meter_read(rig):
    sample = rig.service._data_connector.getData()
    rig.service._data_connector.getData = lambda: sample
    rig.timers.func()
    rig.respond()
    sample["/Ac/Power"] = 250
    rig.drain()
    assert rig.paths["/Diagnostics/Shadow/Generation"] == 14000
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] == 14000


def test_minimal_service_expires_without_a_meter_probe_or_monitor(monkeypatch):
    from driver_lab.bus import FakeDBus
    from driver_lab.service import m, FakeSettingsForService, SpyTimeout

    timers = SpyTimeout()
    result = Future()
    now = 10
    monkeypatch.setattr("time.monotonic", lambda: now)
    monkeypatch.setattr(m.GLib, "idle_add", lambda cb, op: cb(op), raising=False)
    device = SimpleNamespace(
        getData=lambda: {"/Ac/Power": 555}, discard_sample=lambda: None
    )
    service = m.DbusSun2000Service(
        "test.minimal",
        FakeSettingsForService(),
        m._build_dbus_paths(),
        device,
        timeout_add=timers.add,
        service_factory=FakeDBus,
        read_executor=SimpleNamespace(submit=lambda action: result),
    )
    timers.func()
    now += 15
    assert timers.calls[0][1]()
    result.set_result({"/Ac/Power": 555})
    assert service._dbusservice.paths["/Connected"] == 0
    assert service._dbusservice.paths["/Ac/Power"] is None
    assert timers.ms == 5000


@pytest.mark.parametrize("age", [12, 12.01, 13, 14, 18, 18.01])
def test_sample_expiry_and_worker_failure_charge_the_same_cycle_once(rig, age):
    tick = start(rig)
    rig.service._data_connector.getData = lambda: None
    rig.clock.now += 6
    rig.timers.func()
    rig.clock.now += age - 6
    tick()
    rig.drain()
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/ConsecutiveFailures"] == 1
    assert rig.timers.ms == 5000
    rig.clock.now += 5
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Diagnostics/FailureCount"] == 2
    assert rig.timers.ms == 10000


@pytest.mark.parametrize("outage", [1, 3, 7])
def test_lost_offline_publication_retries_independently_of_modbus(
    rig, monkeypatch, outage
):
    tick = start(rig)
    connector = rig.service._data_connector
    connector.getData = lambda: None
    rig.clock.now += 1
    rig.timers.func()
    with monkeypatch.context() as patch:
        patch.setattr(rig.service._dbusservice, "offline", True)
        rig.drain()
        for _ in range(outage):
            rig.clock.now += 1
            tick()
    reads, timers = rig.reads.copy(), rig.timers.calls.copy()
    tick()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Ac/Power"] is None
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] is None
    assert rig.paths["/Diagnostics/SmartMeter/Power"] is None
    assert rig.paths["/Diagnostics/PowerReadiness/R40125/Value"] is None
    assert rig.reads == reads and rig.timers.calls == timers and not rig.work


def test_restored_dbus_does_not_overwrite_a_new_generation(rig, monkeypatch):
    tick = start(rig)
    connector = rig.service._data_connector
    with monkeypatch.context() as patch:
        patch.setattr(connector, "getData", lambda: None)
        patch.setattr(rig.service._dbusservice, "offline", True)
        rig.timers.func()
        rig.drain()
    rig.clock.now += 5
    rig.timers.func()
    rig.drain()
    tick()
    assert rig.paths["/Connected"] == 1
    assert rig.paths["/Ac/Power"] == 14000
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/ConsecutiveFailures"] == 0


def test_late_success_followed_by_stuck_meter_keeps_offline_backoff(rig):
    tick = start(rig)
    rig.clock.now += 5
    rig.timers.func()
    rig.clock.now += 8
    tick()
    rig.respond()
    assert rig.paths["/Connected"] == 1
    rig.clock.now += 5
    tick()
    rig.drain()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/PollingMode"] == "offline"
    assert rig.timers.ms == 5000


@pytest.mark.parametrize("warm", [False, True])
def test_read_error_reports_inverter_offline_even_before_first_valid_pv(rig, warm):
    if warm:
        start(rig)
    rig.service._data_connector.getData = lambda: None
    rig.timers.func()
    rig.drain()
    root = "/Diagnostics/Shadow/Victron/"
    assert rig.paths[root + "State"] == "inverter-lost"
    assert rig.paths[root + "MeterState"] == "inverter-offline"
    assert rig.paths[root + "Reason"] == "inverter-offline"


def test_logged_backoff_matches_scheduled_seconds(rig, caplog):
    rig.service._data_connector.getData = lambda: None
    for seconds in (5, 10):
        rig.timers.func()
        rig.drain()
        assert rig.timers.ms == seconds * 1000
        assert f"retry in {seconds:.1f}s" in caplog.text


def test_fresh_meter_supersedes_a_failed_pair_invalidation(rig, monkeypatch):
    tick = start(rig)
    rig.clock.now += 9
    rig.timers.func()
    rig.respond()
    rig.clock.now += 4

    def lost_flush(notice):
        raise OSError("temporary failure publishing expired pair")

    with monkeypatch.context() as patch:
        patch.setattr(rig.service._cycle, "on_expire", lost_flush)
        tick()
        rig.respond()
    tick()
    rig.drain()
    assert rig.paths["/Diagnostics/SmartMeter/Power"] == 0
    assert rig.paths["/Diagnostics/Shadow/PairIssue"] == "pair-skew"
    assert rig.paths["/Diagnostics/FailureCount"] == 0


@pytest.mark.parametrize("stage", ["pv", "meter", "probe"])
@pytest.mark.parametrize("fault", ["rejected", "lost", "late", "expired"])
def test_watchdog_collects_finished_read_once_even_if_post_fails(rig, stage, fault):
    start(rig)
    tick = rig.timers.calls[0][1]
    rig.clock.now += 6
    rig.timers.func()
    for _ in range(("pv", "meter", "probe").index(stage)):
        rig.respond()
    queued = []

    def post(cb):
        if fault == "rejected":
            raise RuntimeError("cannot add GLib source")
        if fault != "lost":
            queued.append(cb)

    rig.service._cycle.reads.post = post
    operation, future = rig.work.pop()
    future.set_result(operation())
    rig.service._cycle.reads.post = None
    rig.clock.now += 300 if fault == "expired" else 1
    tick()
    rig.drain()
    assert rig.service._cycle.recovered == 1
    assert rig.service._cycle.last_recovery == stage
    assert rig.paths["/Connected"] == int(fault != "expired")
    assert rig.paths["/Diagnostics/FailureCount"] == int(fault == "expired")
    delay = rig.timers.ms
    if fault == "expired":
        assert delay == 5000
        assert rig.paths["/Ac/Power"] is None
    rig.clock.now += delay / 1000
    rig.timers.func()
    assert len(rig.work) == 1
    for cb in queued:
        cb()
        cb()
    assert len(rig.work) == 1
    rig.drain()
    assert rig.paths["/Connected"] == 1
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] == 14000
    assert rig.service._cycle.recovered == 1


def test_lost_notification_for_failed_read_preserves_single_backoff(rig):
    start(rig)
    rig.timers.func()
    callbacks = []
    rig.service._cycle.reads.post = callbacks.append
    _, future = rig.work.pop()
    future.set_exception(OSError("loopback connection lost"))
    rig.service._cycle.reads.post = None
    tick = rig.timers.calls[0][1]
    tick()
    callbacks.pop()()
    tick()
    assert rig.paths["/Connected"] == 0
    assert rig.paths["/Ac/Power"] is None
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.timers.ms == 5000
    assert not rig.work
    rig.clock.now += 5
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Connected"] == 1
    assert rig.service._cycle.recovered == 1


def test_offline_drops_the_previous_inverter_rating(rig):
    start(rig)
    rig.service._data_connector.getData = lambda: None
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Ac/MaxPower"] is None


def test_reverified_session_cannot_reuse_an_old_meter_or_probe_cycle(rig):
    start(rig)
    rig.clock.now += 1
    rig.reads.clear()
    rig.service._data_connector.session_restored = True
    rig.timers.func()
    rig.respond()
    assert rig.paths["/Diagnostics/SmartMeter/Power"] is None
    assert rig.paths["/Diagnostics/Shadow/Total/Limit"] is None
    rig.drain()
    assert [r[0] for r in rig.reads if isinstance(r, tuple)] == [37100, 40125]


@pytest.mark.parametrize("stage", ["pv", "meter", "probe"])
def test_permanent_stall_stops_service_once_without_accepting_late_reply(rig, stage):
    tick = start(rig)
    rig.clock.now += 6
    rig.timers.func()
    for _ in range(("pv", "meter", "probe").index(stage)):
        rig.respond()
    before = rig.reads.copy()
    rig.clock.now += 13
    assert tick()
    assert rig.paths["/Connected"] == 0
    rig.clock.now += 287
    assert tick()
    rig.clock.now += 0.01
    with pytest.raises(TimeoutError, match=stage):
        tick()
    assert rig.paths["/Diagnostics/FailureCount"] == 1
    assert rig.paths["/Diagnostics/Shadow/Victron/Limit"] is None
    assert rig.reads == before and len(rig.work) == 1
    scheduled = rig.timers.calls.copy()
    rig.respond()
    rig.service._update()
    tick()
    assert rig.paths["/Connected"] == 0
    assert not rig.work and rig.timers.calls == scheduled


def test_completed_but_unannounced_read_does_not_require_process_restart(rig):
    tick = start(rig)
    rig.timers.func()
    rig.clock.now += 3600
    action, future = rig.work.pop()
    rig.service._cycle.reads.post = lambda cb: None
    future.set_result(action())
    rig.service._cycle.reads.post = None
    tick()
    assert rig.paths["/Connected"] == 0 and rig.timers.ms == 5000
    rig.clock.now += 5
    rig.timers.func()
    rig.drain()
    assert rig.paths["/Connected"] == 1


def test_worker_finishing_during_offline_publication_still_drains(rig):
    tick = start(rig)
    cycle = rig.service._cycle
    rig.timers.func()
    rig.clock.now += 301
    action, future = rig.work.pop()
    cycle._post = lambda cb: None
    publish = cycle.publisher.publish_offline

    def finish(*args):
        publish(*args)
        future.set_result(action())

    cycle.publisher.publish_offline = finish
    assert tick()
    assert tick()
    assert rig.timers.ms == 5000 and rig.paths["/Connected"] == 0
    assert rig.paths["/Diagnostics/FailureCount"] == 1
