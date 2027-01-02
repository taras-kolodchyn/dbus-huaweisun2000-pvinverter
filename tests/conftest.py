"""Local-only pytest runs with an optional reproducible execution order."""

from ipaddress import ip_address
import random
import sys
from pathlib import Path

pytest_plugins = ("driver_lab.dongle",)


def offline_sockets(event, args):
    # AF_UNIX is used by the private Venus lab. Never resolve external names
    # or open a TCP connection to the installation in the unit-test process.
    if event not in ("socket.connect", "socket.bind", "socket.sendto"):
        return
    address = args[-1]
    if isinstance(address, tuple):
        host = address[0]
        if host == "localhost":
            return
        try:
            if ip_address(host).is_loopback:
                return
        except ValueError:
            pass
        raise RuntimeError("Only loopback sockets are allowed in driver tests")


def pytest_addoption(parser):
    parser.addoption(
        "--shuffle-seed", type=int, help="Shuffle test items with this seed"
    )


def pytest_configure(config):
    sys.addaudithook(offline_sockets)
    root = Path(__file__).resolve().parents[1]
    for source in ("src", "tools"):
        sys.path.insert(0, str(root / source))


def pytest_collection_modifyitems(config, items):
    seed = config.getoption("--shuffle-seed")
    if seed is not None:
        random.Random(seed).shuffle(items)
