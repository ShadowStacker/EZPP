"""Live current plot: ACS724 min/max envelope and mean, INA3221 joined trace,
dashed lines where a UART rule matched, and a cursor at a time picked in the
UART log or the Events list."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg

from PySide6.QtCore import Qt

from ezpp.core.livebuffer import Window

from . import theme

RULE_COLOR = "#b78cff"


class CurrentPlot(pg.PlotWidget):
    def __init__(self) -> None:
        super().__init__(background=theme.BG)
        pi = self.getPlotItem()
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("left", "Current", units="A")
        pi.setLabel("bottom", "Time since start", units="s")
        for axis in ("left", "bottom"):
            ax = pi.getAxis(axis)
            ax.setPen(pg.mkPen(theme.BORDER))
            ax.setTextPen(pg.mkPen(theme.MUTED))
        pi.setMenuEnabled(False)
        pi.getAxis("left").setWidth(64)  # same as the range lane, so the times line up
        self.setMouseEnabled(x=False, y=True)

        amber = pg.mkColor(theme.AMBER)
        fill = pg.mkColor(theme.AMBER)
        fill.setAlpha(70)
        self._lo = pg.PlotDataItem(pen=pg.mkPen(fill, width=1))
        self._hi = pg.PlotDataItem(pen=pg.mkPen(fill, width=1))
        self._band = pg.FillBetweenItem(self._lo, self._hi, brush=pg.mkBrush(fill))
        self._mean = pg.PlotDataItem(pen=pg.mkPen(amber, width=1.6), connect="finite")
        self._ina = pg.PlotDataItem(pen=pg.mkPen(theme.BLUE, width=2.0), connect="finite")
        for item in (self._band, self._lo, self._hi, self._mean, self._ina):
            self.addItem(item)
        legend = pi.addLegend(offset=(-10, 10), labelTextColor=theme.MUTED,
                              brush=pg.mkBrush(theme.PANEL), pen=pg.mkPen(theme.BORDER))
        legend.addItem(self._mean, "ACS724 · fast")
        legend.addItem(self._ina, "INA3221 · precise")
        self._rule_lines: list[pg.InfiniteLine] = []
        self._cursor = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(theme.TEXT, width=1))
        self._cursor.setVisible(False)
        self._cursor.setZValue(20)
        self.addItem(self._cursor, ignoreBounds=True)

    def set_view(self, t0: float, t1: float) -> None:
        self.setXRange(t0, t1, padding=0)

    def set_cursor(self, t: float | None) -> None:
        self._cursor.setVisible(t is not None)
        if t is not None:
            self._cursor.setValue(t)

    def update_rule_lines(self, hits: list[tuple[float, str]], max_labels: int = 12) -> None:
        """Dashed lines at UART-rule matches: (time, rule name), oldest first."""
        hits = hits[-40:]
        while len(self._rule_lines) < len(hits):
            line = pg.InfiniteLine(
                angle=90, movable=False,
                pen=pg.mkPen(RULE_COLOR, width=1, style=Qt.DashLine),
                label="", labelOpts={"position": 0.96, "color": RULE_COLOR,
                                     "fill": pg.mkBrush(theme.PANEL), "anchors": [(0, 0), (0, 0)]})
            line.setZValue(10)
            self.addItem(line, ignoreBounds=True)
            self._rule_lines.append(line)
        labels = len(hits) <= max_labels
        for line, (t, name) in zip(self._rule_lines, hits):
            line.setValue(t)
            line.label.setFormat(name if labels else "")
            line.setVisible(True)
        for line in self._rule_lines[len(hits):]:
            line.setVisible(False)

    def update_window(self, w: Window | None, seconds: float) -> None:
        self.set_acs(w)
        if w is not None:
            self.setXRange(w.t_end - seconds, w.t_end, padding=0)

    def set_acs(self, w: Window | None) -> None:
        """The ACS724 envelope and mean, without moving the view."""
        if w is None:
            for item in (self._lo, self._hi, self._mean):
                item.setData([], [])
            return
        # The envelope can't draw through gaps (NaN): draw 0 there.
        self._lo.setData(w.t, np.nan_to_num(w.vmin, nan=0.0))
        self._hi.setData(w.t, np.nan_to_num(w.vmax, nan=0.0))
        self._mean.setData(w.t, w.vmean)

    def update_ina(self, w: Window | None) -> None:
        if w is None:
            self._ina.setData([], [])
        else:
            self._ina.setData(w.t, w.vmean)
