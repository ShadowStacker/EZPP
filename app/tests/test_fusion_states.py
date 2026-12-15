"""Fusion of the two current paths, and power states."""

import numpy as np
import pytest

from ezpp.core.fusion import FusionEngine, fuse, fuse_bins
from ezpp.core.states import (
    DEFAULT_STATES, OTHER, StateDef, classify, segments, states_from_json, states_to_json,
    summarize,
)
from ezpp.device.simulator import sim_current_A

RATE = 100_000
CYCLE = 2.184e-3
HALF = 0.000294


def waveform(seconds=4.0, offset=0.0068, seed=0):
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    true = sim_current_A((np.arange(n) % (4 * RATE)) * 1000 // (4 * RATE))
    rng = np.random.default_rng(seed)
    acs = true + offset + (rng.random(n) + rng.random(n) - 1) * 0.007
    ti = np.arange(0, seconds, CYCLE) + 0.0003
    ina = np.interp(ti, t, true) + rng.normal(0, 2e-6, len(ti))
    return t, true, acs, ti, ina


def test_fusion_removes_offset_and_noise_keeps_spikes():
    t, true, acs, ti, ina = waveform()
    f = fuse(t, acs, ti, ina, HALF, CYCLE)
    for sl in (slice(10_000, 40_000), slice(100_000, 170_000), slice(200_000, 260_000)):
        assert f[sl].mean() == pytest.approx(true[sl].mean(), abs=5e-6)   # sleep, TX, RX
        assert f[sl].std() < 2e-5                                          # ACS724 σ is ~3 mA
    spike = slice(47_600, 48_800)                                         # 8.5 mA BLE spike, 12 ms
    assert f[spike].max() == pytest.approx(0.0085, abs=1e-3)
    assert f.mean() == pytest.approx(true.mean(), rel=1e-3)
    # An unusable INA3221 cycle (NaN) is skipped, not propagated
    ina[100:110] = np.nan
    assert np.isfinite(fuse(t, acs, ti, ina, HALF, CYCLE)).all()
    # Without INA3221 data the ACS724 is returned as it is
    assert np.array_equal(fuse(t[:100], acs[:100], [], [], HALF, CYCLE), acs[:100].astype(np.float32))


def test_live_engine_matches_offline():
    t, true, acs, ti, ina = waveform(2.0)
    e = FusionEngine(HALF, CYCLE)
    out = []
    for k in range(0, len(t), 256):
        e.feed_acs(t[k], 1 / RATE, acs[k:k + 256])
        lag = t[k] - 0.01                       # INA data arrives ~10 ms late
        sel = (ti >= lag) & (ti < lag + 256 / RATE)
        e.feed_ina(ti[sel], ina[sel])
        out += e.take()
    out += e.take(force=True)
    f = np.concatenate([b[2] for b in out])
    assert len(f) == len(t)
    assert f.mean() == pytest.approx(true.mean(), rel=2e-3)


def test_fuse_bins():
    lo, hi, mean = fuse_bins(np.array([0.0, 1.0]), np.array([2.0, 3.0]), np.array([1.0, 2.0]),
                             np.array([0.5, np.nan]))
    assert lo.tolist() == [-0.5, 1.0] and hi.tolist() == [1.5, 3.0] and mean.tolist() == [0.5, 2.0]


def test_states_on_the_node_waveform():
    dt = 1e-3
    t = np.arange(0, 8, dt) + dt / 2
    a = sim_current_A(((t % 4) * 250).astype(int))
    st = classify(t, a, dt, DEFAULT_STATES)
    rows = {r.name: r for r in summarize(a, st, dt, DEFAULT_STATES)}
    assert rows["TX"].seconds == pytest.approx(1.84) and rows["TX"].count == 2
    assert rows["TX"].mean_A == pytest.approx(0.122)
    assert rows["Sleep"].mean_A == pytest.approx(12e-6)
    assert rows["BLE"].count == 6                        # the 12 ms spikes fall through RX's 20 ms
    assert rows["MCU"].seconds == pytest.approx(0.16)   # the 3 mA wake-up
    assert sum(r.charge_C for r in rows.values()) == pytest.approx(np.sum(a) * dt)
    assert segments(t, st, dt)[0][2] == DEFAULT_STATES.index(
        next(d for d in DEFAULT_STATES if d.name == "Sleep"))


def test_state_conditions_and_json():
    dt = 1e-3
    t = np.arange(0, 1, dt) + dt / 2
    a = np.full(len(t), 0.01)
    defs = [StateDef("M0 high", "#fff", None, None, "marker:0"),
            StateDef("between", "#fff", None, None, "between:go:stop"),
            StateDef("rest", "#fff", None, None, "", 0.3)]
    st = classify(t, a, dt, defs, marker_history=[[(0.0, 0), (0.1, 1), (0.2, 0)], [], [], []],
                  rule_hits=[(0.5, "go", ""), (0.6, "stop", ""), (0.95, "go", "")])
    assert (st[100:200] == 0).all() and (st[500:600] == 1).all() and (st[950:] == 1).all()
    assert (st[200:500] == 2).all()                    # 300 ms: long enough
    assert (st[600:950] == 2).all() and (st[:100] == OTHER).all()   # 100 ms: too short
    assert states_from_json(states_to_json(DEFAULT_STATES)) == DEFAULT_STATES
