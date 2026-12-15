"""Auto-ranging: the Python mirror of firmware/lib/ezpp_core/autorange (same
scenarios as the firmware's native tests) and the simulator's behaviour."""

import numpy as np
import pytest

from ezpp.core.autorange import (
    HIGH, LOW, MID, AutoRangeConfig, AutoRanger, JoinResult, fast_target, join_cycle,
)
from ezpp.core.ina import InaConversion
from ezpp.device.simulator import SimTransport, sim_current_A
from ezpp.protocol import Event, EventKind, InaBlock, InaFlag, StreamDecoder, parse

V, OV, SW = InaFlag.VALID, InaFlag.OVERFLOW, InaFlag.RANGE_SWITCH
MS = 1_000_000


def cycle(rng, s1, s2, s3, extra=0):
    out = []
    for ch, s in ((1, s1), (2, s2), (3, s3)):
        f = extra | (OV if s >= 4095 else 0)
        if not f & (OV | SW):
            f |= V
        out.append((ch, rng, f, s))
    return out


def test_join_cycle():
    j = join_cycle(cycle(LOW, 3, 30, 300))
    assert j.ok and j.ch == 3 and j.amps == pytest.approx(1.2e-3) and not j.overflow
    j = join_cycle(cycle(LOW, 305, 3050, 4095))
    assert j.ok and j.overflow and j.ch == 2 and j.amps == pytest.approx(0.122)
    assert join_cycle(cycle(HIGH, 305, 173, 182)).ch == 1
    j = join_cycle(cycle(MID, 30, 300, 100, SW))
    assert not j.ok and j.switching


def test_fast_target():
    c = AutoRangeConfig()
    assert fast_target(c, LOW, 0.011) == LOW
    assert fast_target(c, LOW, 0.012) == MID
    assert fast_target(c, LOW, 0.200) == HIGH
    assert fast_target(c, MID, 0.100) == MID
    assert fast_target(c, MID, 0.140) == HIGH
    assert fast_target(c, HIGH, 0.0) == HIGH


def joined(amps, ok=True, overflow=False):
    return JoinResult(ok, 1 if ok else 0, amps, overflow, False)


def test_up_and_down_with_hold():
    a = AutoRanger()
    assert a.on_cycle(LOW, joined(5e-3), 0) == LOW
    assert a.on_cycle(LOW, joined(7e-3), 2 * MS) == MID
    assert a.on_cycle(LOW, joined(0.122), 2 * MS) == HIGH
    a.note_switch(3 * MS)
    assert a.on_cycle(HIGH, joined(0.01), 4 * MS) == HIGH
    assert a.on_cycle(HIGH, joined(0.01), 8 * MS) == HIGH
    assert a.on_cycle(HIGH, joined(0.01), 9 * MS) == MID
    a.note_switch(9 * MS)
    assert a.on_cycle(MID, joined(1e-3), 12 * MS) == MID
    assert a.on_cycle(MID, joined(5e-3), 15 * MS) == MID
    assert a.on_cycle(MID, joined(1e-3), 16 * MS) == MID
    assert a.on_cycle(MID, joined(1e-3), 20 * MS) == MID
    assert a.on_cycle(MID, joined(1e-3), 21 * MS) == LOW


def test_overflow_and_switching():
    a = AutoRanger()
    assert a.on_cycle(LOW, joined(0.005, True, True), 0) == MID
    assert a.on_cycle(HIGH, joined(0, False, True), 0) == HIGH
    assert a.on_cycle(MID, JoinResult(switching=True), 100 * MS) == MID


def test_config_from_descriptor():
    c = AutoRangeConfig.from_descriptor(SimTransport().descriptor()["autorange"])
    assert c == AutoRangeConfig()


# ------------------------------------------------------------ simulator, offline

def offline(t: SimTransport, until_ns: int):
    """Generate up to until_ns without the real-time thread; return packets."""
    t.streaming = True   # so events are emitted
    t._advance_to(until_ns)
    t._ina_flush(force=True)
    return [parse(p) for p in StreamDecoder().feed(t.read_data(1 << 27, 0.1))]


def fresh(**kw) -> SimTransport:
    t = SimTransport(seed=7, **kw)
    t._start_ns = 0
    t._range_switch_ns = t._seen_switch = -(1 << 62)
    return t


def test_auto_ranging_over_two_cycles():
    t = fresh()
    t.send_line("RANGE AUTO")
    assert t.read_line(1) == "OK"
    objs = offline(t, 8_000_000_000)
    conv = InaConversion.from_descriptor(t.descriptor()["sensors"][1])
    j = [conv.join(o.times_ns(), o.records) for o in objs if isinstance(o, InaBlock)]
    amps = np.concatenate([x.amps for x in j])
    rng = np.concatenate([x.range for x in j])
    ts = np.concatenate([x.t_ns for x in j]) / 1e9
    switches = [o for o in objs if isinstance(o, Event) and o.kind == EventKind.RANGE]
    assert switches and all(e.value == 1 for e in switches)   # all made by auto-ranging
    assert np.isnan(amps).mean() < 0.02                       # few unusable cycles
    # Each phase of the second cycle in the range meant for it.
    phase = lambda lo, hi: np.unique(rng[(ts >= 4 + lo) & (ts < 4 + hi)])  # noqa: E731
    assert list(phase(0.05, 0.45)) == [LOW]     # sleep, 12 µA
    assert list(phase(0.90, 1.70)) == [HIGH]    # LoRa TX, 122 mA
    assert list(phase(1.95, 2.75)) == [MID]     # RX, 6.1 mA
    sel = ts >= 4
    assert np.nanmean(amps[sel]) == pytest.approx(sim_current_A(np.arange(1000)).mean(), rel=0.01)
    # In LOW, sleep is resolved to a few µA instead of HIGH's 400 µA steps.
    sleep = amps[(ts >= 4.05) & (ts < 4.45)]
    assert np.nanmean(sleep) == pytest.approx(12e-6, abs=3e-6)


def test_fast_path_trips_within_a_fraction_of_a_millisecond():
    t = fresh()
    t.send_line("INA:CT 8244 140")   # slow INA3221 (25 ms cycles): only the fast path is quick
    t.send_line("RANGE AUTO")
    assert [t.read_line(1), t.read_line(1)] == ["OK", "OK"]
    offline(t, 300 * MS)                         # sleep: settles in LOW
    assert t.range == LOW
    t_step = t._start_ns + t._produced * 1_000_000_000 // t.rate   # next ACS sample
    t.set_load(0.050, t_step)
    objs = offline(t, 330 * MS)
    ev = [o for o in objs if isinstance(o, Event) and o.kind == EventKind.RANGE]
    assert ev[0].a == MID and ev[0].b == LOW and ev[0].value == 1
    assert 0 <= ev[0].t_ns - t_step <= 250_000    # 16 samples at 100 kSPS = 160 µs


def test_overcurrent_cuts_the_dut_off():
    t = fresh()
    offline(t, 100 * MS)
    t.set_load(1.5, 100 * MS)
    objs = offline(t, 200 * MS)
    ev = [o for o in objs if isinstance(o, Event)]
    kinds = [(e.kind, e.a) for e in ev]
    assert (EventKind.FAULT, 1) in kinds and (EventKind.DUT_POWER, 0) in kinds
    fault = next(e for e in ev if e.kind == EventKind.FAULT)
    # The 16-sample average is reported as it passes the 1000 mA limit.
    assert 1000 <= fault.value <= 1150
    t.send_line("DUT:FAULT?")
    assert t.read_line(1) == f"OK 1,{fault.value}"
    t.send_line("DUT:PWR?")
    assert t.read_line(1) == "OK 0"
    # Off means no current, on both paths.
    conv = InaConversion.from_descriptor(t.descriptor()["sensors"][1])
    after = [conv.join(o.times_ns(), o.records) for o in objs if isinstance(o, InaBlock)]
    a = np.concatenate([x.amps for x in after])[-20:]
    assert np.nanmax(np.abs(a)) < 1e-3
    t.set_load(0, 200 * MS)
    t.send_line("DUT:PWR ON")
    t.send_line("DUT:FAULT?")
    assert [t.read_line(1), t.read_line(1)] == ["OK", "OK 0"]


def test_auto_needs_the_ina():
    t = SimTransport()
    t.ina_present = False
    t.send_line("RANGE AUTO")
    assert t.read_line(1).startswith("ERR 103")
