"""Trigger detection: the same cases as firmware/test/test_core (test_trigger_*)."""

import numpy as np

from ezpp.core.trigger import FALL, LONGER, RISE, SHORTER, SINGLE, TriggerDetector


def test_rise_hysteresis_holdoff():
    d = TriggerDetector(RISE, 0.050, 0.005, 0, 100)
    d.armed = True
    v = [0.060, 0.0, 0.051, 0.047, 0.052, 0.040, 0.060, 0.0, 0.06]
    t = [0, 1, 2, 3, 4, 5, 6, 7, 208]
    fires = d.feed(t[:4], v[:4]) + d.feed(t[4:], v[4:])     # split across two calls
    assert [f.t for f in fires] == [2, 208] and d.count == 2


def test_fall_single_and_disarmed():
    d = TriggerDetector(FALL, 3.0, 0.05, 0, 0, SINGLE)
    assert d.feed([0, 1], [3.3, 2.9]) == []                  # not armed
    d.armed = True
    fires = d.feed([2, 3, 4, 5], [3.2, 2.95, 3.3, 2.0])
    assert [f.t for f in fires] == [3] and not d.armed


def test_pulse_width():
    longer = TriggerDetector(LONGER, 0.5, 0.0, 10)
    shorter = TriggerDetector(SHORTER, 0.5, 0.0, 10)
    longer.armed = shorter.armed = True
    t = np.array([0, 100, 105, 200, 220])
    v = np.array([0, 1, 0, 1, 0])
    fl = longer.feed(t, v)
    fs = shorter.feed(t, v)
    assert [(f.t, f.width) for f in fl] == [(200, 10)]
    assert [(f.t, f.width) for f in fs] == [(100, 5)]
    # LONGER also fires while the pulse is still on, by time alone
    d = TriggerDetector(LONGER, 0.5, 0.0, 10)
    d.armed = True
    d.feed([0, 50], [0, 1])
    assert d.poll(55) == [] and [f.t for f in d.poll(61)] == [50]


def test_noisy_current_at_100_kSPS():
    # 16-sample-averaged noise must not chatter around the level with 5 mA hysteresis
    rng = np.random.default_rng(3)
    t = np.arange(100_000)
    amps = np.where((t // 20_000) % 2 == 1, 0.122, 0.006) + rng.normal(0, 0.0007, len(t))
    d = TriggerDetector(RISE, 0.050, 0.005, 0, 0)
    d.armed = True
    fires = d.feed(t, amps)
    assert [f.t for f in fires] == [20_000, 60_000]
