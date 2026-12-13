import numpy as np

from ezpp.core.acs import AcsConversion
from ezpp.device.simulator import sim_acs_raw, sim_current_A


def raw_for(amps, supply=5.0):
    v = (supply / 2 + 0.4 * supply / 5 * amps) * (2 / 3)
    return np.array([round(v * 4095 / 3.3)], dtype=np.uint16)


def test_zero_and_one_amp():
    c = AcsConversion()
    assert abs(c.to_amps(raw_for(0.0))[0]) < c.amps_per_count
    assert abs(c.to_amps(raw_for(1.0))[0] - 1.0) < c.amps_per_count


def test_ratiometric_supply_correction():
    c = AcsConversion()
    supply_raw = round(4.8 * 0.5 / 3.3 * 4095)
    amps = c.to_amps(raw_for(0.5, supply=4.8), supply_raw)[0]
    assert abs(amps - 0.5) < 2 * c.amps_per_count


def test_offset():
    c = AcsConversion(offset_A=0.010)
    assert abs(c.to_amps(raw_for(0.010))[0]) < c.amps_per_count


def test_from_descriptor():
    c = AcsConversion.from_descriptor({"adc_bits": 12, "vref_V": 3.3, "divider": 0.6667,
                                       "sens_V_per_A": 0.4, "zero_V": 2.5})
    assert c.divider == 0.6667 and c.sens_V_per_A == 0.4


def test_simulated_cycle_average_is_accurate():
    """Noise and 3 mA ADC steps average out: the mean over one 4 s cycle matches the profile."""
    rate = 20_000
    n = rate * 4
    raw = sim_acs_raw(0, n, rate, np.random.default_rng(3))
    measured = float(AcsConversion().to_amps(raw).mean())
    expected = float(sim_current_A(np.arange(1000)).mean())
    assert abs(measured - expected) / expected < 0.01
