"""Timed ESS simulation fixtures. All transport is in memory."""

import socket
import pytest


@pytest.fixture
def session(monkeypatch):
    from ess_dongle import TimedDongle

    def forbid(*args, **kwargs):
        pytest.fail("in-memory tests cannot open sockets")

    monkeypatch.setattr(socket, "socket", forbid)
    return TimedDongle


def started(session, **options):
    lab = session(**options)
    assert not lab.request(9000)
    lab.advance(2000)
    assert lab.observed == 30000 and lab.power == 12000
    assert lab.request(9000)
    return lab


def measured_until(lab, end, *, solar_floor=11500):
    """Separate synthetic site meter and irradiance channel at one hertz."""
    for stamp in range((lab.now // 1000 + 1) * 1000, end + 1, 1000):
        lab.advance(stamp)
        lab.site_sample(stamp, lab.physical_w, solar_floor)
    lab.advance(end)


def staircase(session, **options):
    lab = session(**options)
    for i, w in enumerate((9000, 8950, 8900, 8850)):
        lab.advance(2000 + i * 2000, defer_dispatch=True)
        assert lab.request(w)
    lab.advance(10000)
    return lab
