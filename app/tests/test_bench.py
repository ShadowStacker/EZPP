"""Bench-test analysis on synthetic INA3221 data, and a full dry run on the simulator."""

import json

import numpy as np
import pytest

from ezpp import bench
from ezpp.core.ina import InaConversion
from ezpp.device.simulator import SimInaModel, SimTransport
from ezpp.protocol import INA_RECORD, RANGE_NAMES, InaFlag

CYCLE_NS = 2_184_000


def records(amps: float, rng: int, model: SimInaModel, n: int = 400, seed: int = 0):
    """n conversion cycles of a steady current, as the firmware would send them."""
    sh, bus = model.read(np.full(n, amps), rng, np.random.default_rng(seed))
    recs = np.zeros(3 * n, dtype=INA_RECORD)
    t = np.zeros(3 * n, dtype=np.int64)
    for i in range(n):
        for ch in (1, 2, 3):
            k = 3 * i + ch - 1
            s = int(sh[i, ch - 1])
            over = s >= 4095 or s <= -4096
            recs[k] = (0, ch, rng, (0 if over else InaFlag.VALID) | InaFlag.BUS_VALID
                       | (InaFlag.OVERFLOW if over else 0), i & 0xFF, s, bus[i, ch - 1])
            t[k] = i * CYCLE_NS + ch * 700_000
    return t, recs


def analyse(amps, rng_name, model=None, acs_offset=0.0):
    model = model or SimInaModel()
    rng = RANGE_NAMES.index(rng_name)
    t, recs = records(amps, rng, model)
    to_s = lambda t_ns: np.asarray(t_ns) * 1e-9
    acs_t = np.arange(0, t[-1] * 1e-9, 1e-4)
    acs_v = np.full(len(acs_t), amps + acs_offset)
    return bench.analyse_range(InaConversion(), rng, t, recs, acs_t, acs_v, to_s)


def by_name(result, part):
    return [c for c in result.checks if part in c.name]


@pytest.mark.parametrize("rng, amps", [("HIGH", 0.200), ("MID", 0.050), ("LOW", 0.005)])
def test_healthy_hardware_passes(rng, amps):
    r = analyse(amps, rng)
    assert r.ina_mean_A == pytest.approx(amps, rel=0.02)
    assert {c.status for c in r.checks} <= {bench.PASS, bench.SKIP}
    assert all(c.status == bench.PASS for c in by_name(r, "vs CH"))


def test_wrong_shunt_on_ch2_is_named():
    m = SimInaModel()
    m.shunt_ohm = np.array([0.1, 0.1, 10.0])   # module's stock R100 left on CH2
    r = analyse(0.050, "MID", m)
    bad = by_name(r, "CH2 vs CH1")
    assert bad and bad[0].status == bench.FAIL
    assert "like 0.1 Ω, not 1 Ω" in bad[0].detail


def test_bypass_fet_not_switching():
    m = SimInaModel()
    m.bypass_ohm = 1e9                          # FET never turns on
    r = analyse(0.010, "HIGH", m)
    ch3 = by_name(r, "CH3 bypassed")[0]
    # CH3 overflows at 16 mA full scale, so it is CH2 that shows the fault here
    ch2 = by_name(r, "CH2 bypassed")[0]
    assert ch2.status == bench.FAIL and "pin 5" in ch2.detail
    assert ch3.status in (bench.FAIL, bench.SKIP)


def test_swapped_inputs():
    r = analyse(-0.050, "HIGH")
    assert by_name(r, "direction")[0].status == bench.FAIL


def test_acs_disagreement():
    assert by_name(analyse(0.100, "HIGH", acs_offset=0.002), "ACS724")[0].status == bench.PASS
    assert by_name(analyse(0.100, "HIGH", acs_offset=0.020), "ACS724")[0].status == bench.FAIL


def test_ranges_agree_and_fit():
    conv = InaConversion()
    rs = [analyse(0.005, n) for n in ("HIGH", "MID", "LOW")]
    checks = bench.compare_ranges(conv, rs)
    assert len(checks) == 2 and all(c.status == bench.PASS for c in checks)
    fit = bench.fit_acs([(0.0, 0.001), (0.1, 0.103), (0.5, 0.511)])
    assert fit["gain"] == pytest.approx(1.02, abs=0.01)
    assert fit["offset_A"] == pytest.approx(0.001, abs=0.001)
    assert bench.fit_acs([(0.1, 0.1)]) is None


def test_dry_run_on_simulator(tmp_path):
    s = bench.BenchSession(SimTransport())
    b = bench.Bench(s, interactive=False, seconds=1.0, tol=bench.Tolerances())
    try:
        rep = b.run()
    finally:
        s.close()
    assert rep.verdict() != bench.FAIL, [c for c in rep.all_checks if c.status == bench.FAIL]
    assert len(rep.loads) == 1 and len(rep.loads[0]["ranges"]) == 3
    md, js = bench.save(rep, tmp_path)
    assert "# EZPP bench test" in md.read_text(encoding="utf-8")
    assert json.loads(js.read_text(encoding="utf-8"))["verdict"] == rep.verdict()


def test_interactive_prompts(tmp_path):
    answers = iter(["", "q"])                   # load 1 unknown, then finish
    s = bench.BenchSession(SimTransport())
    b = bench.Bench(s, interactive=True, seconds=0.5, tol=bench.Tolerances(),
                    ask=lambda _: next(answers))
    try:
        rep = b.run(link=False)
    finally:
        s.close()
    assert len(rep.loads) == 1
