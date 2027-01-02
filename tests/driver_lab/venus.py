"""Load Venus adapters with scoped platform imports, keeping the real driver."""

from contextlib import contextmanager
import importlib
import sys
from types import SimpleNamespace

import dbus_huaweisun2000_pvinverter as package
from dbus_huaweisun2000_pvinverter.settings_fallback import SettingsDevice
from .bus import FakeDBus


class BusConnection(SimpleNamespace):
    TYPE_SYSTEM = "system"
    TYPE_SESSION = "session"

    def __new__(cls, *args, **kwargs):
        return super().__new__(cls)


class GLib:
    @staticmethod
    def timeout_add(ms, callback):
        raise AssertionError("Use an explicit test scheduler")


@contextmanager
def platform_modules():
    glib = SimpleNamespace(DBusGMainLoop=object)
    loop = SimpleNamespace(glib=glib)
    bus = SimpleNamespace(BusConnection=BusConnection)
    gi = SimpleNamespace(repository=SimpleNamespace(GLib=GLib))
    platform = {
        "dbus": SimpleNamespace(mainloop=loop, bus=bus),
        "dbus.mainloop": loop,
        "dbus.mainloop.glib": glib,
        "gi": gi,
        "gi.repository": gi.repository,
        "vedbus": SimpleNamespace(VeDbusService=FakeDBus),
        "settingsdevice": SimpleNamespace(SettingsDevice=SettingsDevice),
    }
    # Only the modules bound to these platform adapters must be reloaded.
    # Preserve identities of unrelated dependencies and the package entry point.
    names = ("main", "settings", "poll_cycle", "lifecycle")
    scoped = [f"{package.__name__}.{name}" for name in names]
    saved = {k: sys.modules[k] for k in [*platform, *scoped] if k in sys.modules}
    attrs = {k: vars(package)[k] for k in names if k in vars(package)}
    path = sys.path.copy()
    try:
        for key in scoped:
            sys.modules.pop(key, None)
        sys.modules.update(platform)
        yield
    finally:
        sys.path[:] = path
        for key in [*platform, *scoped]:
            sys.modules.pop(key, None)
        sys.modules.update(saved)
        for key in names:
            vars(package).pop(key, None)
        vars(package).update(attrs)


with platform_modules():
    service = importlib.import_module(".main", package.__name__)
    settings = importlib.import_module(".settings", package.__name__)
    poll_cycle = importlib.import_module(".poll_cycle", package.__name__)
