"""Capture modes: the controller's decisions, and recordings in each mode."""

import os
import time

import h5py
import numpy as np
import pytest

from ezpp.device.session import DeviceSession
from ezpp.device.simulator import SimTransport
from ezpp.record.capture import CaptureConfig, CaptureController, preset
from ezpp.record.reader import Recording

S = 1_000_000_000


class FakeRecorder:
    def __init__(self):
        self.windows = []

    def add_window(self, start, end, trig, desc):
        self.windows.append((start, end, trig, desc))


def controller(**kw):
    rec = FakeRecorder()
    return CaptureController(CaptureConfig(**kw), rec), rec


def test_triggered_holdoff_and_single():
    c, rec = controller(mode="triggered", source="CURRENT", pre_s=0.2, post_s=1.0, holdoff_s=1.0)
    for t in (1, 1.5, 2.6):
        c.on_device_trigger(int(t * S))
    assert [w[2] / S for w in rec.windows] == [1, 2.6]          # 1.5 s is inside the hold-off
    assert rec.windows[0][:2] == (int(0.8 * S), int(2.0 * S))
    c, rec = controller(mode="triggered", source="CURRENT", single=True)
    c.on_device_trigger(S)
    c.on_device_trigger(5 * S)
    assert len(rec.windows) == 1
    c.on_time(int(2.5 * S))
    assert not c.finished                                        # the window is still open
    c.on_time(4 * S)
    assert c.finished and "single" in c.state.stopped


def test_and_then_in_either_order():
    c, rec = controller(mode="triggered", source="CURRENT", then_rule="tx-start", then_s=0.5,
                        holdoff_s=0)
    c.on_device_trigger(1 * S)
    c.on_rule("tx-start", int(1.3 * S))                          # after: confirmed
    c.on_rule("tx-start", int(5.0 * S))                          # the log line first …
    c.on_device_trigger(int(5.02 * S))                           # … then the current: confirmed
    c.on_device_trigger(9 * S)
    c.on_time(int(9.7 * S))
    c.on_rule("tx-start", int(9.8 * S))                          # too late: not confirmed
    assert [round(w[2] / S, 2) for w in rec.windows] == [1.0, 5.02]


def test_uart_and_dut_sources_and_interval():
    c, rec = controller(mode="triggered", source="UART", rule="fault", holdoff_s=0)
    c.on_rule("tx-start", S)
    c.on_rule("fault", 2 * S)
    c.on_dut_power(True, 3 * S)
    assert [w[2] / S for w in rec.windows] == [2]
    c, rec = controller(mode="triggered", source="DUT_ON")
    c.on_dut_power(False, S)
    c.on_dut_power(True, 2 * S)
    assert [w[2] / S for w in rec.windows] == [2]
    c, rec = controller(mode="interval", length_s=2, every_s=10)
    for t in np.arange(0, 25, 0.5):
        c.on_time(int(t * S))
    assert [(w[0] / S, w[1] / S) for w in rec.windows] == [(0, 2), (10, 12), (20, 22)]


def test_stop_conditions():
    c, _ = controller(mode="continuous", stop_after_s=5)
    c.on_time(0)
    c.on_time(4 * S)
    assert not c.finished
    c.on_time(5 * S)
    assert c.finished and c.state.stopped == "5 s passed"
    c, _ = controller(mode="rundown", stop_vdut_V=3.3)
    c.on_vdut(np.array([0, S // 2]), np.array([3.4, 3.35]))
    c.on_vdut(np.array([S, int(1.5 * S)]), np.array([3.29, 3.28]))
    assert not c.finished                                        # below for only 0.5 s
    c.on_vdut(np.array([2 * S, int(2.5 * S)]), np.array([3.27, 3.26]))
    assert c.finished and "V_DUT" in c.state.stopped
    q = [0.0]
    c, _ = controller(mode="continuous", stop_charge_mAh=1.0, stop_rule="fault")
    c.charge_C = lambda: q[0]
    c.on_time(0)
    q[0] = 3.7
    c.on_time(S)
    assert "1 mAh" in c.state.stopped
    c, _ = controller(mode="continuous", stop_rule="fault")
    c.on_rule("fault", S)
    assert "fault" in c.state.stopped


def test_presets_and_summary():
    p = preset("TX burst")
    p.stop_captures = 7
    assert preset("TX burst").stop_captures == 0                  # a copy
    assert "then" not in p.summary().lower() or "tx-start" in p.summary()
    assert p.summary().startswith("Wait for I > 50 mA ↑ → tx-start within 500 ms")
    assert preset("Battery run-down").summary().startswith("Log 1-second statistics until")
    assert CaptureConfig.from_dict({**p.to_dict(), "unknown": 1}) == p


def _record(tmp_path, cfg, seconds, uart=True):
    s = DeviceSession(SimTransport())
    s.connect()
    if uart:
        s.set_uart(True)
    path = str(tmp_path / f"{cfg.mode}.h5")
    s.start_recording(path, capture=cfg)
    end = time.monotonic() + seconds
    while s.recorder is not None and time.monotonic() < end:
        time.sleep(0.05)
    stopped_by_itself = s.recorder is None
    s.close()
    return path, stopped_by_itself


def test_triggered_recording(tmp_path):
    cfg = preset("TX burst")
    cfg.stop_after_s, cfg.stop_captures = 0, 2
    path, by_itself = _record(tmp_path, cfg, 9)
    assert by_itself
    with Recording(path) as r:
        caps = r.captures()
        assert [round(c[2], 2) for c in caps] == [0.86, 4.86]     # the TX starts
        assert r.f.attrs["stop_reason"] == "2 captures"
        # raw samples only inside the windows: 2 × 2.2 s
        assert r.acs_samples == pytest.approx(2 * 2.2 * 100_000, rel=0.03)
        assert len(r._segments) == 2
        # statistics throughout
        assert r.f["stats/1s"].shape[0] >= 6
        t, v = r.acs_raw(caps[0][0], caps[0][1])
        assert v.max() > 0.11                                       # the transmission is in it
        assert len(r.acs_raw(3.0, 4.5)[0]) == 0                     # between captures: nothing


def test_interval_and_rundown_recordings(tmp_path):
    cfg = CaptureConfig(mode="interval", length_s=0.5, every_s=2.0, stop_after_s=4.7)
    path, by_itself = _record(tmp_path, cfg, 7, uart=False)
    assert by_itself
    with Recording(path) as r:
        assert len(r.captures()) == 3
        assert r.acs_samples == pytest.approx(3 * 0.5 * 100_000, rel=0.05)
    cfg = CaptureConfig(mode="rundown", source="", stop_after_s=3.2)
    path, by_itself = _record(tmp_path, cfg, 6, uart=False)
    assert by_itself
    with h5py.File(path, "r") as f:
        assert f["acs/raw"].shape[0] == 0 and f["ina/samples"].shape[0] == 0
        assert f["overview/acs/L1"].shape[0] == 0                  # no fine overview for days-long runs
        assert f["overview/acs/L3"].shape[0] >= 30
        assert f["stats/1s"].shape[0] >= 3
    with Recording(path) as r:
        w = r.ina_window(0, r.duration_s, 100)
        assert np.isfinite(w.vmean).sum() > 10                      # viewable from the overview
        assert os.path.getsize(path) < 400_000
