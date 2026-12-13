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


def test_append_points_marks_gaps():
    b = LiveBuffer(100)
    b.append_points(np.array([0.0, 0.002, 0.004]), np.array([1.0, 2.0, 3.0]), max_gap=0.005)
    b.append_points(np.array([0.006, 0.050, 0.052]), np.array([4.0, 5.0, 6.0]), max_gap=0.005)
    t, v = b.latest(1.0)
    assert b.gaps == 1
    assert len(v) == 7 and np.isnan(v[4]) and 0.006 < t[4] < 0.050
    assert list(v[~np.isnan(v)]) == [1, 2, 3, 4, 5, 6]
