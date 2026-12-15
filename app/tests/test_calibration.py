"""Calibration: the model, fitting, the device commands, and a full
calibration of the simulator (which has deliberate errors)."""

import time

import numpy as np
import pytest

from ezpp.core.acs import AcsConversion
from ezpp.core.calibration import Calibration, fit_acs, fit_gain
from ezpp.core.ina import InaConversion
from ezpp.device.calibrate import Calibrator
from ezpp.device.session import CommandError, DeviceSession
from ezpp.device.simulator import SimErrors, SimTransport
from ezpp.protocol import INA_RECORD, InaFlag


def test_device_json_round_trip_and_commands():
    c = Calibration([0.9966, 0.993, 1.0045], [3.9e-4, -4.2e-5, 3.8e-6], 2.4973, 0.4028, 1.003,
                    1765584000, "Fluke 87V", "eeprom", "ok")
    back = Calibration.from_device(c.to_dict())
    assert back == c
    cmds = c.commands()
    assert cmds[0] == "CAL:INA 1 0.9966 0.00039"
    assert "CAL:ACS 2.4973 0.4028" in cmds and cmds[-1] == "CAL:NOTE Fluke 87V"
    assert not c.problems() and Calibration().is_default and not c.is_default
    bad = Calibration(ina_gain=[1.5, 1, 1], acs_sens_V_per_A=0.2)
    assert len(bad.problems()) == 2


def test_fits():
    # raw reads 0.7 % high with a 4 µA offset
    refs = [3.3e-3, 10e-3]
    raws = [r * 1.007 + 4e-6 for r in refs]
    g = fit_gain(refs, raws, 4e-6)
    assert g == pytest.approx(1 / 1.007, rel=1e-9)
    zero, sens = fit_acs([0, 0.033, 0.15], [2.4973 + 0.4028 * a for a in (0, 0.033, 0.15)])
    assert (zero, sens) == (pytest.approx(2.4973), pytest.approx(0.4028))
    with pytest.raises(ValueError):
        fit_acs([0.0, 0.001], [2.5, 2.5004])


def test_apply_to_conversions():
    ina, acs = InaConversion(), AcsConversion()
    Calibration([1, 1, 0.99], [0, 0, 1e-5], 2.49, 0.41, 1.01).apply(ina, acs)
    rec = np.zeros(1, dtype=INA_RECORD)
    rec["ch"], rec["shunt"], rec["bus"], rec["flags"] = 3, 250, 500, InaFlag.BUS_VALID
    # 250 · 40 µV / 10 Ω = 1 mA raw → 0.99 mA − 10 µA
    assert ina.channel_amps(rec)[0] == pytest.approx(0.98e-3)
    assert ina.bus_volts(rec)[0] == pytest.approx(4.04)
    assert (acs.zero_V, acs.sens_V_per_A) == (2.49, 0.41)


def test_device_commands_and_eeprom():
    SimTransport.eeprom.clear()
    s = DeviceSession(SimTransport(serial="SIMCMD"))
    s.connect()
    assert s.calibration.source == "default" and s.calibration.eeprom == "blank"
    with pytest.raises(CommandError) as e:
        s.command("CAL:INA 1 1.6 0")
    assert e.value.code == 102
    s.start_stream()
    with pytest.raises(CommandError) as e:
        s.command("CAL:SAVE")
    assert e.value.code == 103          # flash write would stall sampling
    s.stop_stream()
    cal = Calibration(ina_gain=[1.0, 0.995, 1.0], note="bench DMM")
    saved = s.save_calibration(cal)
    assert saved.source == "eeprom" and saved.ina_gain[1] == pytest.approx(0.995)
    assert saved.date > 1_700_000_000 and saved.note == "bench DMM"
    assert s.ina.channels[2].gain == pytest.approx(0.995)
    s.close()
    # A new connection finds it in the (simulated) EEPROM
    s2 = DeviceSession(SimTransport(serial="SIMCMD"))
    s2.connect()
    assert s2.calibration.source == "eeprom" and s2.calibration.note == "bench DMM"
    assert "bench DMM" in s2.calibration_summary()
    s2.restore_default_calibration()
    assert s2.calibration.is_default and s2.calibration.source == "eeprom"
    s2.close()


def _measure(c, seconds=0.6):
    c.start_measure()
    time.sleep(seconds)
    return c.finish_measure()


def test_full_calibration_of_the_simulator():
    SimTransport.eeprom.clear()
    s = DeviceSession(SimTransport(errors=SimErrors.typical(), serial="SIMCAL"))
    s.connect()
    s.command("SIM:WAVE OFF")      # only the "reference resistor" load
    c = Calibrator(s)
    c.begin()
    c.prepare_zero()
    assert s.dut_on is False and s.range == "LOW"
    time.sleep(0.15)
    c.set_zero(_measure(c), vbus_ref_V=4.0)
    for rng, loads in {0: (3.3, 10), 1: (33, 70), 2: (150, 500)}.items():
        c.prepare_range(rng)
        for ma in loads:
            s.command(f"SIM:LOAD {ma}")
            time.sleep(0.12)
            p = c.add_point(rng, ma * 1e-3, _measure(c))
            ina_before, ina_after, _, acs_after = c.errors(p)
            assert abs(ina_before) > 2e-3       # the simulator is 0.3–0.7 % off
            assert abs(ina_after) < 2e-4
            if ma >= 10:
                assert abs(acs_after) < 3e-3
    new = c.result()
    assert new.acs_sens_V_per_A == pytest.approx(0.4028, rel=2e-3)
    assert new.acs_zero_V == pytest.approx(2.4973, abs=5e-4)
    assert new.ina_gain[0] == pytest.approx(1 / 1.0034, rel=3e-4)
    c.note = "test"
    c.save()
    c.end()
    assert s.calibration.source == "eeprom" and s.dut_on is True
    assert s.range == "HIGH" and not s.streaming      # put back as it was
    # Calibrated readings of loads it was not calibrated at
    s.start_stream()
    for rng, ma in (("LOW", 5), ("MID", 50), ("HIGH", 300)):
        s.set_range(rng)
        s.command(f"SIM:LOAD {ma}")
        time.sleep(0.5)
        _, v = s.ina_buffer.latest(0.25)
        assert np.nanmean(v) == pytest.approx(ma * 1e-3, rel=5e-4), rng
    _, a = s.buffer.latest(0.25)
    assert np.mean(a) == pytest.approx(0.3, rel=3e-3)
    s.stop_stream()
    s.close()


def test_range_change_during_a_point_is_refused():
    s = DeviceSession(SimTransport())
    s.connect()
    c = Calibrator(s)
    c.begin()
    c.prepare_range(1)
    c.start_measure()
    time.sleep(0.2)
    s.set_range("HIGH")
    time.sleep(0.2)
    m = c.finish_measure()
    with pytest.raises(RuntimeError, match="range changed"):
        c.add_point(1, 0.03, m)
    c.end()
    s.close()


def test_readings_from_before_a_range_switch_are_ignored():
    """Measuring right after the wizard switched range: records taken just
    before the switch are still on their way and must not spoil the point."""
    from ezpp.core.calibration import Probe
    from ezpp.core.ina import InaConversion
    from ezpp.core.acs import AcsConversion
    from ezpp.protocol import INA_RECORD

    def recs(rng, shunt):
        r = np.zeros(3, dtype=INA_RECORD)
        r["ch"], r["range"], r["flags"], r["shunt"] = (1, 2, 3), rng, InaFlag.VALID, shunt
        return r

    p = Probe(InaConversion(), AcsConversion())
    p.feed_ina(recs(2, 100))          # HIGH, in flight
    p.feed_ina(recs(1, 900))          # MID: the point
    p.feed_ina(recs(1, 910))
    m = p.result()
    assert m.range_order == [2, 1] and not m.switched_during(1)
    assert m.ina_mean(2, 1) == pytest.approx(905 * 40e-6 / 1.0)
    p.feed_ina(recs(2, 100))          # …and a real switch after the point started
    assert p.result().switched_during(1)
