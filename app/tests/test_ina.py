"""INA3221 conversion, range joining and the simulator's INA model."""

import numpy as np
import pytest

from ezpp.core.ina import InaConversion
from ezpp.device.simulator import SimInaModel, SimTransport, sim_current_A
from ezpp.protocol import (
    INA_RECORD, InaFlag, PacketType, StreamDecoder, encode_ina_block, parse,
)

V, OV, SW, BUS = InaFlag.VALID, InaFlag.OVERFLOW, InaFlag.RANGE_SWITCH, InaFlag.BUS_VALID
LOW, MID, HIGH = 0, 1, 2


def records(rows):
    """rows: (ch, range, flags, cycle, shunt, bus)"""
    r = np.zeros(len(rows), dtype=INA_RECORD)
    for i, (ch, rg, fl, cy, sh, bu) in enumerate(rows):
        r[i] = (i * 700_000, ch, rg, fl, cy, sh, bu)
    return r


def cycle(rg, cy, s1, s2, s3, flags=(V | BUS, V | BUS, V | BUS), bus=(500, 499, 480)):
    return [(1, rg, flags[0], cy, s1, bus[0]), (2, rg, flags[1], cy, s2, bus[1]),
            (3, rg, flags[2], cy, s3, bus[2])]


def join(rows, conv=None):
    r = records(rows)
    return (conv or InaConversion()).join(r["dt"].astype(np.int64), r)


def test_channel_conversion():
    r = records(cycle(HIGH, 0, 305, 173, 182))
    amps = InaConversion().channel_amps(r)
    assert amps[0] == pytest.approx(0.122)           # 305 · 40 µV / 0.1 Ω
    assert amps[1] == pytest.approx(173 * 40e-6)     # bypassed: meaningless, but converted


def test_join_picks_finest_channel_in_circuit():
    rows = cycle(HIGH, 0, 305, 173, 182) + cycle(MID, 1, 30, 300, 182) + cycle(LOW, 2, 3, 30, 300)
    j = join(rows)
    assert list(j.ch) == [1, 2, 3]
    assert j.amps == pytest.approx([0.122, 0.012, 0.0012])
    assert list(j.range) == [HIGH, MID, LOW]
    assert j.vdut == pytest.approx([3.84] * 3)       # CH3 bus, 480 · 8 mV


def test_join_falls_back_when_the_fine_channel_overflows():
    # LOW range, 122 mA: the 10 Ω channel overflows, the 1 Ω one is still good.
    j = join(cycle(LOW, 0, 305, 3050, 4095, flags=(V | BUS, V | BUS, OV | BUS)))
    assert j.ch[0] == 2
    assert j.amps[0] == pytest.approx(0.122)


def test_range_switch_makes_a_gap():
    j = join(cycle(MID, 0, 30, 300, 100, flags=(SW, SW, SW)) + cycle(MID, 1, 30, 300, 100))
    assert np.isnan(j.amps[0]) and j.ch[0] == 0
    assert j.amps[1] == pytest.approx(0.012)
    assert np.isnan(j.vdut[0])                        # BUS_VALID not set


def test_calibration_gain_and_offset():
    conv = InaConversion()
    conv.channels[1].gain = 1.01
    conv.channels[1].offset_A = 0.001
    j = join(cycle(HIGH, 0, 305, 0, 0), conv)
    assert j.amps[0] == pytest.approx(0.122 * 1.01 - 0.001)


def test_descriptor_channels():
    desc = SimTransport().descriptor()["sensors"][1]
    conv = InaConversion.from_descriptor(desc)
    assert conv.present and conv.vdut_ch == 3
    assert conv.channels[3].shunt_ohm == 10.0 and conv.channels[3].ranges == (0,)
    assert conv.cycle_s == pytest.approx(2.184e-3)


def test_sim_model_matches_firmware():
    # Same numbers as test_sim_ina_model in firmware/test/test_core.
    m, rng = SimInaModel(), np.random.default_rng(0)
    sh, bus = m.read(np.array([0.122]), HIGH, rng)
    assert abs(sh[0, 0] - 305) <= 1 and abs(sh[0, 1] - 173) <= 2
    sh, bus = m.read(np.array([0.122]), LOW, rng)
    assert abs(sh[0, 1] - 3050) <= 1 and sh[0, 2] == 4095 and abs(bus[0, 2] - 439) <= 1
    sh, _ = m.read(np.array([12e-6]), LOW, rng)
    assert abs(sh[0, 2] - 3) <= 1


@pytest.mark.parametrize("rng_name", ["LOW", "MID", "HIGH"])
def test_full_cycle_average_in_every_range(rng_name):
    """One whole 4 s waveform through the simulated INA3221 and the joiner:
    the average must match the true average in every range."""
    t = SimTransport(seed=3)
    t.send_line(f"RANGE {rng_name}")
    assert t.read_line(1) == "OK"
    t._start_ns = 0
    t._range_switch_ns = -(1 << 62)  # switched long before this cycle
    t._ina_cycles_until(4_000_000_000)
    t._ina_flush(force=True)
    dec = StreamDecoder()
    conv = InaConversion.from_descriptor(t.descriptor()["sensors"][1])
    amps = []
    for p in dec.feed(t.read_data(1 << 24, 0.1)):
        assert p.type == PacketType.INA_BLOCK
        b = parse(p)
        amps.append(conv.join(b.times_ns(), b.records).amps)
    amps = np.concatenate(amps)
    assert np.isfinite(amps).all()                   # nothing lost, no switch
    true_mean = sim_current_A(np.arange(1000)).mean()
    assert amps.mean() == pytest.approx(true_mean, rel=0.005)


def test_ina_block_golden_bytes():
    # Same record as test_ina_block_encoding in the firmware tests.
    payload = encode_ina_block([1000, 900], [1, 2], [2, 2], [V | BUS, OV], [7, 7],
                               [-2, 4095], [500, 0])
    assert payload[:12] == (900).to_bytes(8, "little") + b"\x02\x00\x00\x00"
    assert payload[12:24] == bytes([100, 0, 0, 0, 1, 2, 0x09, 7, 0xFE, 0xFF, 0xF4, 0x01])
