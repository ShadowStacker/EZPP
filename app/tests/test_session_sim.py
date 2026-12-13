"""End-to-end: DeviceSession against the simulated device."""

import time

import pytest

from ezpp.device.session import CommandError, DeviceSession
from ezpp.device.simulator import SimTransport


@pytest.fixture
def session():
    s = DeviceSession(SimTransport())
    s.connect()
    yield s
    s.close()


def wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_identity_and_descriptor(session):
    assert session.idn.startswith("EZPP,simulator")
    assert session.rate_hz == 100_000
    assert session.descriptor["sensors"][0]["id"] == "acs724"


def test_command_errors(session):
    with pytest.raises(CommandError) as e:
        session.command("NOPE")
    assert e.value.code == 101
    with pytest.raises(CommandError) as e:
        session.command("ACS:RATE 5")
    assert e.value.code == 102
    with pytest.raises(CommandError) as e:
        session.command("RANGE MID")
    assert e.value.code == 105


def test_stream_delivers_expected_rate(session):
    session.set_rate(50_000)
    assert session.rate_hz == 50_000
    session.start_stream()
    with pytest.raises(CommandError) as e:
        session.command("ACS:RATE 10000")
    assert e.value.code == 103  # not while streaming
    t0 = time.monotonic()
    assert wait_for(lambda: session.samples >= 50_000)
    elapsed = time.monotonic() - t0
    session.stop_stream()
    assert session.samples / elapsed == pytest.approx(50_000, rel=0.25)
    st = session.decoder.stats
    assert st.crc_errors == 0 and st.lost_packets == 0 and session.buffer.gaps == 0
    assert session.supply_V == pytest.approx(5.0, abs=0.01)
    assert wait_for(lambda: any("Stream stopped" in e.text for e in session.log))


def test_lost_and_corrupted_packets_are_detected():
    s = DeviceSession(SimTransport(drop_every=40, corrupt_every=57))
    s.connect()
    try:
        s.start_stream()
        assert wait_for(lambda: s.acs_blocks >= 300)
        s.stop_stream()
        st = s.decoder.stats
        assert st.lost_packets > 0
        assert st.crc_errors > 0
        assert s.buffer.gaps > 0  # lost blocks show as gaps, not joined data
    finally:
        s.close()


def test_protocol_version_mismatch():
    class OldDevice(SimTransport):
        def _handle(self, line):
            if line.upper() == "SYS:VER?":
                return "OK 2,9.9.9"
            return super()._handle(line)

    s = DeviceSession(OldDevice())
    with pytest.raises(RuntimeError, match="protocol v2"):
        s.connect()
    s.transport.close()
