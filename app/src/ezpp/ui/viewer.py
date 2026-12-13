"""Recording viewer: one window per opened .h5 file.

The trace is the fused one (both paths, core/fusion.py), computed for the
span on screen; power states, capture windows (shaded, and a Captures tab),
and the discharge curve (DUT voltage against charge used, from the 1-second
statistics) come with it.


Zoom with the mouse wheel and drag to pan; the data for the visible span is
fetched on every change, from the overview pyramid when zoomed out and from
the raw samples when zoomed in, so a long recording stays fast. Below the
plot: the range lane and the UART / marker / LTC lanes; cards with the
statistics of the visible span; the recording's UART log and Events (click
one to centre it). A recording still being written refreshes once a second.
"""

from __future__ import annotations

import os
import time

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QMainWindow, QPushButton, QSplitter, QToolBar, QVBoxLayout,
    QWidget,
)

import pyqtgraph as pg
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from ezpp.core import fusion
from ezpp.core import states as st_core
from ezpp.core.livebuffer import Window
from ezpp.core.uartlog import RuleSet
from ezpp.record.reader import Recording, _reduce

from . import theme
from .lane import EventLanes, RangeLane, StateLane
from .logpane import BottomTabs
from .main_window import StatCard, fmt_current, fmt_power
from .plot import CurrentPlot


def fmt_duration(s: float) -> str:
    if not np.isfinite(s):
        return "—"
    if s < 1:
        return f"{s * 1e3:.1f} ms"
    if s < 120:
        return f"{s:.2f} s"
    m, sec = divmod(int(round(s)), 60)
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} m {sec:02d} s" if h else f"{m} m {sec:02d} s"


def fmt_charge(c: float) -> str:
    if not np.isfinite(c):
        return "—"
    mah = c / 3.6
    return f"{mah * 1e3:.2f} µAh" if abs(mah) < 1e-2 else f"{mah:.4g} mAh"


FUSE_RAW_MAX = 1_000_000   # samples on screen up to which the fusion runs on raw data


class RecordingWindow(QMainWindow):
    def __init__(self, path: str, rules: RuleSet | None = None, marker_names=None,
                 state_defs=None) -> None:
        super().__init__()
        self.rec = Recording(path)
        self.rules = rules
        self.state_defs = state_defs or list(st_core.DEFAULT_STATES)
        self.setWindowTitle(f"EZPP — {os.path.basename(path)}")
        self.resize(1360, 900)
        self._cursor: float | None = None
        self._build()
        self._load_timeline()
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.setInterval(40)
        self._pending.timeout.connect(self._redraw)
        self.plot.getPlotItem().getViewBox().sigXRangeChanged.connect(lambda *_: self._pending.start())
        self._live = QTimer(self)                  # a recording still being written
        self._live.timeout.connect(self._follow_growth)
        if not self.rec.complete:
            self._live.start(1000)
        self.fit_all()

    # ---------------------------------------------------------------- layout
    def _build(self) -> None:
        r = self.rec
        tb = QToolBar("View")
        tb.setMovable(False)
        self.addToolBar(tb)
        self.fit_btn = QPushButton("Fit all")
        self.zoom_in_btn = QPushButton("Zoom in")
        self.zoom_out_btn = QPushButton("Zoom out")
        self.span_label = QLabel("")
        self.span_label.setObjectName("cardTitle")
        for w in (self.fit_btn, self.zoom_in_btn, self.zoom_out_btn):
            tb.addWidget(w)
        tb.addSeparator()
        tb.addWidget(self.span_label)
        self.fit_btn.clicked.connect(self.fit_all)
        self.zoom_in_btn.clicked.connect(lambda: self.zoom(0.5))
        self.zoom_out_btn.clicked.connect(lambda: self.zoom(2.0))

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        head = QFrame()
        head.setObjectName("card")
        hl = QHBoxLayout(head)
        hl.setContentsMargins(14, 8, 14, 8)
        title = QLabel(r.dut_name or os.path.basename(r.path))
        title.setObjectName("wizTitle")
        self.info = QLabel("")
        self.info.setObjectName("hint")
        self.info.setWordWrap(True)
        hl.addWidget(title)
        hl.addWidget(self.info, 1)
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(12)
        tl.addWidget(head)

        plot_frame = QFrame()
        plot_frame.setObjectName("card")
        pl = QVBoxLayout(plot_frame)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(0)
        self.plot = CurrentPlot()
        self.plot.getPlotItem().setLabel("bottom", "Time since the recording started", units="s")
        self.plot.setMouseEnabled(x=True, y=False)
        vb = self.plot.getPlotItem().getViewBox()
        vb.enableAutoRange(y=True)
        vb.setAutoVisible(y=True)
        self.lane = RangeLane()
        self.state_lane = StateLane()
        self.lanes = EventLanes()
        pl.addWidget(self.plot)
        pl.addWidget(self.lane)
        pl.addWidget(self.state_lane)
        pl.addWidget(self.lanes)
        tl.addWidget(plot_frame, 1)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.c_span = StatCard("Visible span")
        self.c_avg = StatCard("Average", theme.AMBER)
        self.c_min = StatCard("Minimum")
        self.c_peak = StatCard("Peak")
        self.c_charge = StatCard("Charge")
        self.c_energy = StatCard("Energy")
        self.c_volt = StatCard("DUT voltage", theme.BLUE)
        for c in (self.c_span, self.c_avg, self.c_min, self.c_peak, self.c_charge, self.c_energy,
                  self.c_volt):
            cards.addWidget(c)
        tl.addLayout(cards)

        self.tabs = BottomTabs()
        u = self.tabs.uart
        for w in (u.capture, u.baud, u.rules_btn):
            w.setVisible(False)
        u.follow.setChecked(False)
        self.tabs.events.follow.setChecked(False)
        u.jump.connect(self.centre_on)
        self.tabs.events.jump.connect(self.centre_on)
        self.tabs.states.edit_btn.setVisible(False)
        self.captures = QTableWidget(0, 5)
        self.captures.setHorizontalHeaderLabels(["#", "Start (s)", "Trigger (s)", "Length", "Trigger"])
        self.captures.verticalHeader().hide()
        self.captures.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.captures.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.captures.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.captures.cellClicked.connect(self._capture_clicked)
        self.tabs.insertTab(3, self.captures, "Captures")
        self.discharge = pg.PlotWidget(background=theme.BG)
        dp = self.discharge.getPlotItem()
        dp.setLabel("bottom", "Charge used", units="mAh")
        dp.setLabel("left", "DUT voltage", units="V")
        dp.showGrid(x=True, y=True, alpha=0.15)
        self._discharge = dp.plot(pen=pg.mkPen(theme.BLUE, width=1.6))
        self.tabs.insertTab(4, self.discharge, "Discharge")
        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([660, 200])
        root.addWidget(split, 1)
        self.setCentralWidget(central)

    def _load_timeline(self) -> None:
        self.tl = self.rec.timeline(self.rules)
        self.tabs.uart.reset()
        self.tabs.events.reset()
        self.tabs.uart.pull(self.tl.uart)
        self.tabs.events.pull(self.tl.events)
        self._load_captures()
        self._update_info()

    def _update_info(self) -> None:
        r = self.rec
        size = os.path.getsize(r.path) / 1e6
        cal = r.calibration
        if cal.source == "eeprom" and cal.date:
            cal_text = "calibrated " + time.strftime("%Y-%m-%d", time.localtime(cal.date))
        else:
            cal_text = "nominal values (not calibrated)"
        state = "" if r.complete else " · <b>still being written, or not closed (crash?)</b>"
        fw = r.descriptor.get("fw", "?")
        self.info.setText(
            f"{r.created} · {fmt_duration(r.duration_s)} · {size:.1f} MB · "
            f"{r.acs_samples:,} ACS724 samples at {self._rate() / 1000:g} kSPS · "
            f"fw {fw} · {cal_text}{state}"
            + (f"<br>{r.notes}" if r.notes else ""))

    def _rate(self) -> float:
        s = self.rec._sensor("acs724")
        return float(s.get("rate_hz", 0)) if s else 0.0

    # ------------------------------------------------------------ navigation
    def view_range(self) -> tuple[float, float]:
        (x0, x1), _ = self.plot.getPlotItem().getViewBox().viewRange()
        return float(x0), float(x1)

    def set_view(self, t0: float, t1: float) -> None:
        self.plot.setXRange(t0, t1, padding=0)

    def fit_all(self) -> None:
        d = max(self.rec.duration_s, 1e-3)
        vb = self.plot.getPlotItem().getViewBox()
        vb.setLimits(xMin=-0.02 * d, xMax=d * 1.02, minXRange=2e-4)
        self.set_view(0.0, d)
        self._redraw()

    def zoom(self, factor: float) -> None:
        t0, t1 = self.view_range()
        c = self._cursor if self._cursor is not None and t0 <= self._cursor <= t1 else (t0 + t1) / 2
        half = (t1 - t0) * factor / 2
        self.set_view(c - half, c + half)

    def centre_on(self, t: float) -> None:
        t0, t1 = self.view_range()
        half = (t1 - t0) / 2
        self._cursor = t
        self.set_view(t - half, t + half)
        self._redraw()

    def _follow_growth(self) -> None:
        r = self.rec
        before = r.duration_s
        try:
            r.refresh()
            complete = bool(r.f.attrs.get("complete", False)) or r._ended()
        except Exception:
            return
        if r.duration_s != before:
            t0, t1 = self.view_range()
            d = r.duration_s
            self.plot.getPlotItem().getViewBox().setLimits(xMax=d * 1.02)
            if t1 >= before - 1e-3:          # was showing the end: keep following it
                self.set_view(t0 + (d - before), d)
            self._load_timeline()
        if complete:
            self._live.stop()

    # ---------------------------------------------------------------- drawing
    def _redraw(self) -> None:
        t0, t1 = self.view_range()
        bins = max(200, self.plot.width())
        r = self.rec
        acs = r.acs_window(t0, t1, bins)
        ina = r.ina_window(t0, t1, bins) if r.ina_present else None
        fused = self._fused(t0, t1, bins, acs, ina)
        self.plot.set_acs(fused)
        self.plot.update_ina(ina)
        self.plot.set_acs_raw(acs if self.plot.show_acs_raw else None)
        self.plot.set_captures([(a, b) for a, b, _, _ in self._caps if b >= t0 and a <= t1])
        self._update_states(t0, t1)
        self.lane.update_lane(self.tl, t0, t1)
        self.lanes.update_lanes(self.tl, t0, t1)
        self.plot.update_rule_lines([(t, n) for t, n, _ in self.tl.rule_hits if t0 <= t <= t1])
        self.plot.set_cursor(self._cursor)
        span = t1 - t0
        how = "raw samples" if r._level_for("acs", t0, t1, bins) is None else "overview"
        self.span_label.setText(
            f"SHOWING {fmt_duration(span).upper()} OF {fmt_duration(r.duration_s).upper()} · {how}")
        st = r.stats(t0, t1)
        self.c_span.set(fmt_duration(st.seconds), f"{max(t0, 0):.3f} … {min(t1, r.duration_s):.3f} s")
        self.c_avg.set(fmt_current(st.mean_A), st.source)
        self.c_min.set(fmt_current(st.min_A), st.source)
        self.c_peak.set(fmt_current(st.peak_A), "ACS724")
        self.c_charge.set(fmt_charge(st.charge_C), st.source)
        e = st.energy_J
        self.c_energy.set("—" if not np.isfinite(e) else
                          (f"{e * 1e3 / 3.6:.4g} µWh" if e < 3.6 else f"{e / 3.6:.4g} mWh"),
                          f"avg {fmt_power(e / st.seconds)}" if np.isfinite(e) and st.seconds else "")
        self.c_volt.set(f"{st.v_mean:.3f} V" if np.isfinite(st.v_mean) else "—",
                        "INA3221" if np.isfinite(st.v_mean) else "")

    def _fused(self, t0: float, t1: float, bins: int, acs, ina) -> Window | None:
        """Raw samples on screen: fuse them; otherwise move each bin's ACS724
        envelope onto the INA3221 mean."""
        r = self.rec
        if acs is None or not r.ina_present:
            return acs
        if (t1 - t0) * self._rate() <= FUSE_RAW_MAX:      # the full fusion, sample by sample
            t, a = r.acs_raw(t0, t1)
            if len(t):
                ti, ii, _ = r.ina_joined(t0 - 0.01, t1 + 0.01)
                f = fusion.fuse(t, a, ti, ii, r.ina.window_s / 2, r.ina.cycle_s)
                return _reduce(t, np.column_stack([f, f, f]), t0, t1, bins)
        if ina is None:
            return acs
        ok = np.isfinite(ina.vmean)
        if not ok.any():
            return acs
        # the INA3221 mean at every bin, interpolated over bins it has no reading in
        im = np.interp(acs.t, ina.t[ok], ina.vmean[ok])
        lo, hi, mean = fusion.fuse_bins(acs.vmin, acs.vmax, acs.vmean, im)
        return Window(acs.t, lo.astype(np.float32), hi.astype(np.float32),
                      mean.astype(np.float32), acs.t_end)

    def _update_states(self, t0: float, t1: float) -> None:
        r = self.rec
        span = max(t1 - t0, 1e-6)
        bins = int(min(max(span / 1e-3, 200), 20_000))
        acs = r.acs_window(t0, t1, bins)
        ina = r.ina_window(t0, t1, bins) if r.ina_present else None
        w = self._fused(t0, t1, bins, acs, ina)
        if w is None or not len(w.t):
            self.state_lane.update_states([], self.state_defs, t0, t1)
            return
        dt = span / bins
        state = st_core.classify(w.t, w.vmean, dt, self.state_defs, self.tl.marker_history,
                                 list(self.tl.rule_hits))
        self.state_lane.update_states(st_core.segments(w.t, state, dt), self.state_defs, t0, t1)
        self.tabs.states.show_rows(st_core.summarize(w.vmean, state, dt, self.state_defs), span)

    def _load_captures(self) -> None:
        self._caps = self.rec.captures()
        self.captures.setRowCount(len(self._caps))
        for i, (a, b, trig, desc) in enumerate(self._caps):
            for c, v in enumerate([str(i + 1), f"{a:.3f}", f"{trig:.3f}", fmt_duration(b - a), desc]):
                self.captures.setItem(i, c, QTableWidgetItem(v))
        st = self.rec.stats_1s()
        if len(st):
            q = np.cumsum(np.nan_to_num(st["charge_C"])) / 3.6
            self._discharge.setData(q, st["v_mean"], connect="finite")

    def _capture_clicked(self, row: int, _col: int) -> None:
        a, b, _, _ = self._caps[row]
        pad = 0.05 * (b - a)
        self.set_view(a - pad, b + pad)

    def closeEvent(self, event) -> None:
        self._live.stop()
        self.rec.close()
        super().closeEvent(event)
