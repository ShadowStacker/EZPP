import numpy as np

from ezpp.core.livebuffer import LiveBuffer


def test_wraparound_keeps_latest():
    b = LiveBuffer(1000)
    for k in range(5):
        b.append_block(k * 0.3, 0.001, np.full(300, k, dtype=np.float32))
    t, v = b.latest(10.0)
    assert len(v) == 1000
    assert v[-1] == 4 and np.all(np.diff(t) > 0)


def test_window_preserves_spike():
    b = LiveBuffer(200_000)
    v = np.zeros(100_000, dtype=np.float32)
    v[50_000] = 0.5  # one-sample spike
    b.append_block(0.0, 1e-5, v)
    w = b.window(1.0, 100)
    assert np.isclose(w.vmax.max(), 0.5)
    assert np.isclose(w.vmean.max(), 0.5 / 1000, rtol=0.02)


def test_gap_inserts_nan():
    b = LiveBuffer(10_000)
    b.append_block(0.0, 0.001, np.ones(100, dtype=np.float32))
    b.append_block(0.5, 0.001, np.ones(100, dtype=np.float32))  # 0.4 s missing
    assert b.gaps == 1
    _, v = b.latest(10)
    assert np.isnan(v).sum() == 1
