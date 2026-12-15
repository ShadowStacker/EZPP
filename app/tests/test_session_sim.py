"""End-to-end: DeviceSession against the simulated device."""

import time

import numpy as np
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
        session.command("RANGE MIDDLE")
    assert e.value.code == 102
    with pytest.raises(CommandError) as e:
        session.command("INA:CT 140")
    assert e.value.code == 102  # too fast to read out safely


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


def test_ina_streams_and_agrees_with_acs(session):
    assert session.ina_present and session.range == "HIGH"
    session.start_stream()
    assert wait_for(lambda: session.ina_cycles >= 400)
    session.stop_stream()
    # 458 joined cycles per second at the default conversion times
    t, ina = session.ina_buffer.latest(10)
    assert np.isfinite(ina).all()
    assert np.median(np.diff(t)) == pytest.approx(2.184e-3, rel=0.01)
    _, v = session.vdut_buffer.latest(10)
    assert 3.6 < np.mean(v) < 4.0
    # Over the same span, the precise and fast paths must agree.
    t_acs, acs = session.buffer.latest(10)
    sel = (t_acs >= t[0]) & (t_acs <= t[-1])
    assert np.mean(acs[sel]) == pytest.approx(np.mean(ina), abs=2e-3)


def test_range_switch_while_streaming(session):
    session.start_stream()
    assert wait_for(lambda: session.ina_cycles >= 50)
    session.set_range("LOW")
    assert session.command("RANGE?") == "LOW"
    assert wait_for(lambda: any("Range HIGH → LOW" in e.text for e in session.log))
    n = session.ina_cycles
    assert wait_for(lambda: session.ina_cycles >= n + 100)
    session.stop_stream()
    _, v = session.ina_buffer.latest(10)
    assert np.isnan(v).sum() >= 1   # the cycle that straddled the switch


def test_zero_against_ina(session):
    session.conv.offset_A = -0.020   # pretend the ACS724 reads 20 mA high
    session.start_stream()
    assert wait_for(lambda: session.ina_cycles >= 900)  # ~2 s
    offset = session.zero(1.0)
    session.stop_stream()
    assert offset == pytest.approx(0.0, abs=1.5e-3)
    assert any("against the INA3221" in e.text for e in session.log)


def test_dut_power_and_cycle(session):
    assert session.dut_on is True and session.dut_limit_mA == 1000
    session.start_stream()
    assert wait_for(lambda: session.ina_cycles >= 100)
    session.set_dut_power(False)
    assert wait_for(lambda: any(e.text == "DUT power off" for e in session.log))
    n = session.ina_cycles
    assert wait_for(lambda: session.ina_cycles >= n + 60)
    _, v = session.ina_buffer.latest(0.05)
    assert np.nanmax(np.abs(v)) < 1.5e-3          # HIGH range: ±1 count of noise
    session.power_cycle(200)                        # already off: comes back on after 200 ms
    assert wait_for(lambda: session.dut_on is True, timeout=2)
    session.stop_stream()
    kinds = [m.kind for m in session.marks]
    assert kinds.count(5) >= 2                      # DUT_POWER off and on marks for the lane


def test_overcurrent_fault_reported(session):
    session.start_stream()
    assert wait_for(lambda: session.samples >= 20_000)
    session.command("SIM:LOAD 1200")
    assert wait_for(lambda: session.dut_fault_mA is not None)
    assert 1000 <= session.dut_fault_mA <= 1150   # the average as it passed the limit
    assert wait_for(lambda: session.dut_on is False)
    assert any("OVERCURRENT" in e.text for e in session.log)
    session.command("SIM:LOAD 0")
    session.set_dut_power(True)
    assert session.dut_fault_mA is None
    session.stop_stream()


def test_auto_range_session_history(session):
    session.set_range("AUTO")
    assert session.range_auto and session.command("RANGE:AUTO?") == "1"
    session.start_stream()
    assert wait_for(lambda: len(session.range_history) >= 3)   # HIGH at start, then switches
    session.stop_stream()
    assert session.range_history[0][0] == float("-inf")
    assert session.range_history[0][1] == 2
    session.set_range("MID")
    assert not session.range_auto and session.range == "MID"


def test_device_error_packet_is_logged(session):
    import struct
    from ezpp.protocol import PacketType
    session.start_stream()
    session.transport._emit(PacketType.ERROR, struct.pack("<H", 104) + b"INA3221 I2C error (1 so far)")
    assert wait_for(lambda: any("Device error 104" in e.text for e in session.log))
    session.stop_stream()


def test_uart_log_rules_and_markers(session):
    from ezpp.protocol import UartFlag
    assert session.uart_on is False and session.marker_mask == 0
    session.set_uart(True, 921600)
    session.set_markers(0b0111)
    assert session.command("UART?").startswith("1,921600,")
    assert session.command("MARK:EN?") == "7"
    assert session.command("MARK?") == "0,0,0,-"
    session.start_stream()
    # One 4 s cycle has 6 lines; TX starts at 0.864 s
    assert wait_for(lambda: len(session.uart) >= 4, timeout=4)
    session.stop_stream()
    lines = session.uart.snapshot()
    assert lines[0].text.endswith("Wake from light sleep (timer)")
    assert lines[0].level == "DEBUG" and lines[0].flags & UartFlag.SIMULATED
    assert abs(lines[0].t - 0.720) < 0.01
    tx = next(e for e in lines if "Started Tx" in e.text)
    assert [h.rule for h in tx.hits] == ["tx-start"] and abs(tx.t - 0.864) < 0.01
    assert any(r == "tx-start" for _, r, _ in session.rule_hits)
    # M0 went high with the transmission; M2 pulsed with the BLE spike at 0.476 s
    m0 = list(session.marker_history[0])
    assert m0[0][1] == 0 and any(lvl == 1 and abs(t - 0.864) < 0.01 for t, lvl in m0)
    assert any(lvl == 1 and abs(t - 0.476) < 0.01 for t, lvl in session.marker_history[2])
    assert session.marker_lost == 0
    kinds = {e.kind for e in session.events.snapshot()}
    assert {"Stream", "Rule", "Marker"} <= kinds
    assert session.command("UART:LAST?") != ""


def test_ltc_ticks_and_charge_cross_check(session):
    assert session.ltc_C_per_tick == pytest.approx(0.6144, rel=1e-3)
    session.command("SIM:LOAD 800")            # ~0.8 A (TX peaks stay under the 1 A limit)
    session.start_stream()
    assert wait_for(lambda: session.ltc_net >= 2, timeout=4)
    session.stop_stream()
    assert session.command("LTC?").startswith(f"{session.ltc_net},")
    # The three integrals agree: LTC4150 to within a tick, the ACS724 to 2%
    ref = session.ina_charge_C
    assert session.acs_charge_over_ina_span() == pytest.approx(ref, rel=0.02)
    assert abs(session.ltc_charge_C - ref) <= session.ltc_C_per_tick * 1.05
    assert any(e.kind == "LTC4150" for e in session.events.snapshot())
    session.command("SIM:LOAD 0")


def test_markers_off_and_uart_errors(session):
    with pytest.raises(CommandError):
        session.command("MARK:EN 16")
    with pytest.raises(CommandError):
        session.command("UART:BAUD 100")
    session.set_markers(1)
    session.set_markers(0)
    assert session.command("MARK?") == "-,-,-,-"
