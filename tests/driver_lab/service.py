"""Settings, timer recorder and PV service builders."""

from .bus import FakeDBus
from .venus import service as m


class FakeSettingsForService:
    def __init__(self):
        self.values = {
            "custom_name": "test_custom_name",
            "position": 1,
            "update_time_ms": 1000,
        }

    def request_timezone(self):
        from concurrent.futures import Future

        result = Future()
        result.set_result(None)
        return result

    def get_vrm_instance(self):
        return 123

    def get(self, key):
        return self.values.get(key, None)

    def set(self, key, value):
        self.values[key] = value


class FakeConnectorForService:
    def __init__(self):
        self.calls = 0

    def getData(self):
        self.calls += 1
        return {
            "/Ac/Power": 100,
            "/Ac/Current": 5,
        }


class FakeConnectorWithStatus:
    def __init__(self):
        self.calls = 0

    def getData(self):
        self.calls += 1
        return {
            "/Ac/Power": 42,
            "/Ac/Current": 2,
            "status_message": "All good",
        }


class SequencedConnector:
    def __init__(self, samples):
        self.samples = list(samples)
        self.calls = 0

    def getData(self):
        index = min(self.calls, len(self.samples) - 1)
        self.calls += 1
        return dict(self.samples[index])


class SpyTimeout:
    def __init__(self):
        self.called = 0
        self.ms = None
        self.func = None
        self.calls = []

    def add(self, ms, func):
        self.called += 1
        self.ms = ms
        self.func = func
        self.calls.append((ms, func))
        return True


def build_service(
    timeout_impl=None,
    *,
    partnumber="X",
    hardware_version="0",
    model_id=0,
):
    paths = {
        "/Ac/Power": {"initial": 0, "textformat": m.FORMATTERS["w"]},
        "/Ac/Current": {"initial": 0, "textformat": m.FORMATTERS["a"]},
    }
    settings = FakeSettingsForService()
    connector = FakeConnectorForService()
    if timeout_impl is None:

        def _noop(ms, func):
            return True

        timeout_impl = _noop
    svc = m.DbusSun2000Service(
        servicename="test.service",
        settings=settings,
        paths=paths,
        data_connector=connector,
        partnumber=partnumber,
        hardware_version=hardware_version,
        model_id=model_id,
        # new params are keyword-only in the class and safe to pass from tests
        service_factory=FakeDBus,
        timeout_add=timeout_impl,
    )
    return svc, connector
