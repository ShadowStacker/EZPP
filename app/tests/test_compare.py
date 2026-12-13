"""Comparing two recordings aligned on tx-start."""

import math
import time

import numpy as np
import pytest

from ezpp.core import compare
from ezpp.device.session import DeviceSession
from ezpp.device.simulator import SimTransport
from ezpp.record.export import Exporter
from ezpp.record.reader import Recording


def _record(path, load_mA=0.0, seconds=8.7):
    s = DeviceSession(SimTransport())
    s.connect()
    s.set_uart(True)
    s.set_markers(1)
    s.set_range("AUTO")
    if load_mA:
        s.command(f"SIM:LOAD {load_mA}")
    s.start_recording(path)
    time.sleep(seconds)
    s.stop_stream()
    s.close()


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    d = tmp_path_factory.mktemp("cmp")
    a, b = str(d / "a.h5"), str(d / "b.h5")
    _record(a)
    _record(b, load_mA=0.5)          # B draws 0.5 mA more, all the time
    return a, b


def test_anchors_and_alignment(pair):
    a, _ = pair
    with Recording(a) as r:
        tl = r.timeline()
        tx = compare.anchors(r, tl, "rule", rule="tx-start")
        assert [round(t, 3) for t in tx] == [0.864, 4.864]
        m0 = compare.anchors(r, tl, "marker", marker=0)
        assert [round(t, 3) for t in m0] == [0.864, 4.864]
        assert compare.anchors(r, tl, "start") == [0.0]
        al = compare.aligned(r, tx, pre=0.5, post=3.0)
        assert len(al.used) == 2 and al.cycles.shape == (2, 3500)
        # 0.1 s after tx-start: transmitting; 1.5 s after: receiving
        assert al.mean[np.argmin(abs(al.t - 0.1))] == pytest.approx(0.122, abs=0.002)
        assert al.mean[np.argmin(abs(al.t - 1.5))] == pytest.approx(0.0061, abs=3e-4)
        one = compare.aligned(r, tx, pre=0.5, post=3.0, single=True)
        assert len(one.used) == 1
        # TX (0.92 s × 122 mA) + the rest of the window
        assert al.charge_per_cycle_C == pytest.approx(np.sum(al.mean) * 1e-3)


def test_figures_and_table(pair):
    a, b = pair
    figs = []
    for name, path in (("A", a), ("B", b)):
        with Recording(path) as r:
            tl = r.timeline()
            tx = compare.anchors(r, tl, "rule", rule="tx-start")
            al = compare.aligned(r, tx, 0.5, 3.0)
            s = Exporter(r).summary(0, 8.0)
            figs.append(compare.figures(name, s, al, tx, 3000, 0.8))
    fa, fb = figs
    assert fa.avg_A == pytest.approx(29.965e-3, rel=5e-3)
    assert fb.avg_A - fa.avg_A == pytest.approx(0.5e-3, abs=0.1e-3)
    assert fa.sleep_A == pytest.approx(12e-6, abs=5e-6)
    assert fa.cycle_s == pytest.approx(4.0, abs=1e-3)
    assert fb.charge_per_cycle_C - fa.charge_per_cycle_C == pytest.approx(0.5e-3 * 3.5, rel=0.1)
    assert fa.battery_days == pytest.approx(3000 * 0.8 / 29.965 / 24, rel=5e-3)
    rows = {r[0]: r for r in compare.table(fa, fb)}
    assert rows["Average current"][3].startswith("+1.")          # ~ +1.7 %
    assert rows["Battery life"][3].startswith("-")
    assert rows["Cycles averaged"][1:3] == ("2", "2")
    assert math.isfinite(fa.states["TX"][1]) and fa.states["TX"][1] > 0.9
