"""In-memory Venus path registry. Each service owns its values and metadata."""


class FakeDBus:
    def __init__(self, servicename, register=False, bus=None):
        self.servicename = servicename
        self.bus = bus
        self.registered = False
        self.offline = False
        self.paths = {}
        self.meta = {}

    def add_path(
        self,
        path,
        initial=None,
        gettextcallback=None,
        writeable=False,
        onchangecallback=None,
    ):
        self.paths[path] = initial
        self.meta[path] = {
            "writeable": writeable,
            "gettextcallback": gettextcallback,
            "onchangecallback": onchangecallback,
        }

    def register(self):
        self.registered = True

    def __enter__(self):
        if self.offline:
            raise OSError("test D-Bus unavailable")
        return self.paths

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass
