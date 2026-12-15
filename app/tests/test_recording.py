"""Recording to .h5 and reading it back (docs/spec.md §6)."""

import time

import h5py
import numpy as np
import pytest

from ezpp.device.session import DeviceSession
from ezpp.device.simulator import SimTransport
from ezpp.record import format as F
from ezpp.record.overview import Overview, Stats1s
from ezpp.record.reader import NotARecording, Recording


def test_overview_bins_carry_gaps_and_flush():
    ov = Overview(1_000_000, 1_000_000)                # 1 ms bins
    t = 1_000_000 + np.arange(0, 10_000_000, 100_000)  # 0.1 ms apart, 10 ms
    v = np.arange(100, dtype=float)
    rows = np.vstack([ov.add(t[:37], v[:37]), ov.add(t[37:80], v[37:80]),
                      ov.add(t[95:], v[95:]), ov.flush()])   # 80…94 lost
    assert rows.shape == (10, 3)
    assert rows[3].tolist() == [30, 39, 34.5]               # bin split across two batches
    assert np.isnan(rows[8]).all()                          # the gap stays a gap
    assert rows[9].tolist() == [95, 99, 97]
    s = Stats1s(0)
    out = s.add(np.array([0, 500_000_000, 1_200_000_000]), np.array([1.0, 3.0, 2.0]),
                np.array([4.0, 4.0, np.nan])) + s.flush()
    assert out[0][1:] == (2.0, 1.0, 3.0, 2.0, 8.0, 4.0)     # mean, min, max, C, J, V


@pytest.fixture
def recorded(tmp_path):
    """4.4 s of the simulator in AUTO range with the log and markers on."""
    path = str(tmp_path / "rec.h5")
    s = DeviceSession(SimTransport())
    s.connect()
    s.set_uart(True)
    s.set_markers(0b0111)
    s.set_range("AUTO")
    s.command("CAL:INA 3 1.001 0")     # an unsaved calibration: the file must keep it
    s.load_calibration()
    s.start_recording(path, "node A", "test")
    time.sleep(2.2)
    s.zero(0.5)                        # mid-recording Zero: stored in /acs/offsets
    time.sleep(2.2)
    s.stop_stream()
    info = s.last_recording
    yield path, s, info
    s.close()


def test_file_layout(recorded):
    path, s, info = recorded
    with h5py.File(path, "r") as f:
        a = f.attrs
        assert (a["format"], a["format_version"], bool(a["complete"])) == ("ezpp", "1.0", True)
        assert f["meta"].attrs["dut_name"] == "node A"
        n = f["acs/raw"].shape[0]
        assert n == info.acs_samples and n == pytest.approx(100_000 * a["duration_s"], rel=1e-3)
        assert f["acs/segments"].shape == (1,) and f["acs/offsets"].shape == (2,)
        assert f["overview/acs/L1"].shape[0] == pytest.approx(a["duration_s"] / 1e-3, abs=2)
        assert f["overview/acs/L5"].shape[0] == 1
        assert f["ina/samples"].shape[0] == pytest.approx(3 * 458 * a["duration_s"], rel=0.03)
        assert f["uart/lines"].shape[0] >= 6 and f["events"].shape[0] > 10
        assert f["stats/1s"].shape[0] == int(np.ceil(a["duration_s"]))
        assert a["packets_lost"] == 0


def test_reading_back(recorded):
    path, s, _ = recorded
    with Recording(path) as r:
        assert r.complete and r.dut_name == "node A" and r.ina_present
        assert r.calibration.ina_gain[2] == pytest.approx(1.001)
        assert r.ina.channels[3].gain == pytest.approx(1.001)
        d = r.duration_s
        # One full 4 s waveform cycle: 29.99 mA on average
        st = r.stats(0.0, 4.0)
        assert st.source == "INA3221" and st.mean_A == pytest.approx(29.99e-3, rel=0.01)
        assert st.peak_A == pytest.approx(0.122, abs=0.012)
        assert st.charge_C == pytest.approx(0.12, rel=0.01)
        assert st.v_mean == pytest.approx(3.99, abs=0.03)
        # Overview and raw agree where both apply
        w_ov = r.acs_window(0.8, 1.9, 1000)       # 1.1 ms per bin: overview L1
        assert r._level_for("acs", 0.8, 1.9, 1000) == 1
        t, raw = r.acs_raw(0.8, 1.9)
        assert np.nanmean(w_ov.vmean) == pytest.approx(raw.mean(), rel=2e-3)
        assert np.nanmax(w_ov.vmax) == pytest.approx(raw.max(), abs=1e-6)
        assert r._level_for("acs", 1.0, 1.01, 1000) is None   # zoomed in: raw samples
        assert len(r.acs_window(1.0, 1.01, 1000).t) == 1000
        # Raw conversion matches what the session showed live, Zero included
        t_live, v_live = s.buffer.latest(1.0)
        rec_t, rec_v = r.acs_raw(d - 0.8, d - 0.2)
        live_sel = (t_live >= t_live[-1] - 0.8) & (t_live <= t_live[-1] - 0.2)
        assert rec_v.mean() == pytest.approx(v_live[live_sel].mean(), abs=1.5e-3)
        # The timeline: log with rule matches, markers, range switches
        tl = r.timeline()
        lines = tl.uart.snapshot()
        assert any(h.rule == "tx-start" for e in lines for h in e.hits)
        assert any(lvl == 1 for _, lvl in tl.marker_history[0])
        assert len(tl.range_history) >= 3 and tl.range_history[0][1] == 2
        assert {"Rule", "Marker", "Range"} <= {e.kind for e in tl.events.snapshot()}


def test_lost_packets_make_segments_and_gaps(tmp_path):
    path = str(tmp_path / "gaps.h5")
    s = DeviceSession(SimTransport(drop_every=60))
    s.connect()
    s.start_recording(path)
    time.sleep(1.5)
    s.stop_stream()
    s.close()
    with Recording(path) as r:
        assert len(r._segments) > 3
        w = r.f["overview/acs/L1"][:]
        assert np.isnan(w[:, 2]).sum() > 5          # lost blocks are gaps, not joined
        t, v = r.acs_raw(0, r.duration_s)
        assert np.diff(t).max() > 2e-3


def test_readable_while_recording_and_without_closing(tmp_path):
    path = str(tmp_path / "live.h5")
    s = DeviceSession(SimTransport())
    s.connect()
    rec = s.start_recording(path)
    time.sleep(2.3)
    with Recording(path) as r:                       # SWMR: open while it grows
        assert not r.complete and r.duration_s > 0.8
        d0 = r.duration_s
        time.sleep(1.2)
        r.refresh()
        assert r.duration_s > d0 + 0.5
        assert r.stats(0, r.duration_s).mean_A > 0
    s.stop_stream()
    s.close()
    assert rec.error is None


def test_not_a_recording(tmp_path):
    p = tmp_path / "other.h5"
    with h5py.File(p, "w") as f:
        f["x"] = [1, 2]
    with pytest.raises(NotARecording):
        Recording(str(p))
    (tmp_path / "junk.h5").write_bytes(b"hello")
    with pytest.raises(NotARecording):
        Recording(str(tmp_path / "junk.h5"))


def test_compression_and_size(recorded):
    path, _, info = recorded
    with h5py.File(path, "r") as f:
        raw = f["acs/raw"]
        assert raw.compression is not None or raw._filters   # LZ4 via hdf5plugin
        assert raw.chunks == (F.acs_chunk(100_000),) == (131072,)
    # Raw 200 kB/s at 100 kSPS; with everything else, compressed, well under that
    assert info.bytes < 0.15e6 * info.seconds + 0.2e6


def test_a_fresh_process_reads_the_compressed_data(recorded):
    """The LZ4 filter must be registered by the reader itself, not only by a
    writer that happened to run in the same process."""
    import subprocess
    import sys
    path, _, info = recorded
    code = ("from ezpp.record.reader import Recording; r = Recording(%r); "
            "t, v = r.acs_raw(0.5, 1.0); print(len(t))" % path)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert int(out.stdout.strip()) == pytest.approx(50_000, abs=2)
