"""Exports: CSV, Parquet, summary JSON, serial log, trimmed .h5."""

import csv
import json
import time

import numpy as np
import pytest

from ezpp.device.session import DeviceSession
from ezpp.device.simulator import SimTransport
from ezpp.record.export import Exporter, TableOptions
from ezpp.record.reader import Recording


@pytest.fixture(scope="module")
def rec_path(tmp_path_factory):
    """8.6 s of the simulator: two waveform cycles, log and markers on, AUTO range."""
    SimTransport.eeprom.clear()
    path = str(tmp_path_factory.mktemp("exp") / "node.h5")
    s = DeviceSession(SimTransport())
    s.connect()
    s.set_uart(True)
    s.set_markers(0b011)
    s.set_range("AUTO")
    s.start_recording(path, "node 1", "export test")
    time.sleep(8.6)
    s.stop_stream()
    s.close()
    return path


def read_csv(path, delimiter=","):
    with open(path, encoding="utf-8") as f:
        lines = [ln for ln in f if not ln.startswith("#")]
    return list(csv.DictReader(lines, delimiter=delimiter))


def test_csv_1ms(rec_path, tmp_path):
    with Recording(rec_path) as r:
        files = Exporter(r).csv(str(tmp_path / "a.csv"), 0.0, 8.0)
    assert len(files) == 2
    head = open(files[0], encoding="utf-8").read().splitlines()[:8]
    assert head[0].startswith("# EZPP export 1") and "node 1" in head[3]
    rows = read_csv(files[0])
    assert len(rows) == pytest.approx(8000, abs=2)
    assert list(rows[0]) == ["time_s", "current_A", "current_min_A", "current_max_A", "voltage_V",
                             "power_W", "range", "state", "M0", "M1", "charge_Ah"]
    i = np.array([float(r["current_A"]) for r in rows])
    assert i.mean() == pytest.approx(29.965e-3, rel=5e-3)            # the waveform's true mean
    tx = [r for r in rows if 0.90 < float(r["time_s"]) < 1.70]
    assert {r["state"] for r in tx} == {"TX"} and {r["M0"] for r in tx} == {"1"}
    assert {r["range"] for r in tx} == {"HIGH"}
    assert float(rows[-1]["charge_Ah"]) == pytest.approx(i.sum() * 1e-3 / 3600, rel=1e-6)
    ev = read_csv(files[1])
    assert {"Stream", "Range", "Marker", "Rule"} <= {e["type"] for e in ev}


def test_csv_options(rec_path, tmp_path):
    with Recording(rec_path) as r:
        ex = Exporter(r)
        opts = TableOptions(rows="full", units="milli", delimiter=";", minmax=False, voltage=False,
                            markers=False, events_file=False, header=False, time="unix")
        (f,) = ex.csv(str(tmp_path / "full.csv"), 1.0, 1.5, opts)
        rows = read_csv(f, ";")
        assert len(rows) == pytest.approx(50_000, abs=2)
        assert list(rows[0]) == ["time_unix", "current_mA", "range", "state", "charge_mAh"]
        assert float(rows[0]["time_unix"]) > 1.7e9
        assert np.mean([float(r["current_mA"]) for r in rows[20_000:40_000]]) == pytest.approx(122, abs=0.3)
        (f,) = ex.csv(str(tmp_path / "s.csv"), 0, 8.0, TableOptions(rows="1s", events_file=False))
        assert len(read_csv(f)) == 8
        (f,) = ex.csv(str(tmp_path / "st.csv"), 0, 8.0, TableOptions(rows="states", events_file=False))
        states = read_csv(f)
        tx = [r for r in states if r["state"] == "TX"]
        assert len(tx) == 2 and float(tx[0]["end_s"]) - float(tx[0]["time_s"]) == pytest.approx(0.92, abs=0.002)
        (f,) = ex.csv(str(tmp_path / "iso.csv"), 0, 0.01, TableOptions(time="iso", events_file=False))
        assert "T" in read_csv(f)[0]["time_iso"]


def test_summary_json(rec_path, tmp_path):
    with Recording(rec_path) as r:
        p = Exporter(r).summary_json(str(tmp_path / "s.json"), 0.0, 8.0, capacity_mAh=3000)
    s = json.load(open(p))
    assert s["format"] == "ezpp-summary" and s["duration_s"] == pytest.approx(8.0)
    assert s["avg_current_A"] == pytest.approx(29.965e-3, rel=5e-3)
    assert s["peak_current_A"] == pytest.approx(0.122, abs=0.01)
    assert s["charge_Ah"] == pytest.approx(29.965e-3 * 8 / 3600, rel=5e-3)
    assert s["avg_voltage_V"] == pytest.approx(3.99, abs=0.02)
    tx = next(x for x in s["states"] if x["name"] == "TX")
    assert tx["count"] == 2 and tx["charge_fraction"] > 0.9
    assert s["uart_rules"]["tx-start"] == 2
    assert s["battery"]["life_days"] == pytest.approx(3000 * 0.8 / 29.965 / 24, rel=5e-3)


def test_uart_txt(rec_path, tmp_path):
    with Recording(rec_path) as r:
        p = Exporter(r).uart_txt(str(tmp_path / "log.txt"), 0, 8.0)
    lines = open(p, encoding="utf-8").read().splitlines()
    assert lines[0].startswith("# EZPP serial log") and len(lines) == 1 + 12
    sleep = next(ln for ln in lines if "Entering light sleep" in ln)
    assert "◆ sleep" in sleep


def test_trimmed_h5(rec_path, tmp_path):
    with Recording(rec_path) as r:
        p = Exporter(r).trimmed_h5(str(tmp_path / "trim.h5"), 2.0, 6.0)
        ref = r.stats(2.0, 6.0)
        n_ev = sum(1 for e in r.events() if 2.0 <= r.seconds(e.t_ns) <= 6.0)
        cal_gain = r.calibration.ina_gain
    with Recording(p) as t:
        assert t.complete and t.settings["trimmed_from"]["t0_s"] == 2.0
        assert t.acs_samples == pytest.approx(400_000, abs=2)
        assert t.stats(0, 4.0).mean_A == pytest.approx(ref.mean_A, rel=1e-3)
        assert len(t.events()) == n_ev
        assert len(t.uart_lines()) == 6
        assert t.calibration.ina_gain == cal_gain


def test_parquet(rec_path, tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    with Recording(rec_path) as r:
        p = Exporter(r).parquet(str(tmp_path / "a.parquet"), 0.0, 4.0)
    t = pq.read_table(p)
    assert t.num_rows == pytest.approx(4000, abs=2) and "current_A" in t.column_names
