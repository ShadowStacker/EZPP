"""Recording viewer: one window per opened .h5 file.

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

from ezpp.core.uartlog import RuleSet
from ezpp.record.reader import Recording

from . import theme
from .lane import EventLanes, RangeLane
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


class RecordingWindow(QMainWindow):
    def __init__(self, path: str, rules: RuleSet | None = None, marker_names=None) -> None:
        super().__init__()
        self.rec = Recording(path)
        self.rules = rules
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
        self.lanes = EventLanes()
        pl.addWidget(self.plot)
        pl.addWidget(self.lane)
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
            complete = bool(r.f.attrs.get("complete", False))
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
        self.plot.set_acs(r.acs_window(t0, t1, bins))
        self.plot.update_ina(r.ina_window(t0, t1, bins) if r.ina_present else None)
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

    def closeEvent(self, event) -> None:
        self._live.stop()
        self.rec.close()
        super().closeEvent(event)
