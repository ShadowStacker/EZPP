"""Live current plot: ACS724 min/max envelope and mean, INA3221 joined trace."""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg

from ezpp.core.livebuffer import Window

from . import theme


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

    def update_window(self, w: Window | None, seconds: float) -> None:
        if w is None:
            for item in (self._lo, self._hi, self._mean):
                item.setData([], [])
            return
        # Envelope can't draw through gaps (NaN); replace with the mean there.
        lo = np.where(np.isfinite(w.vmin), w.vmin, np.nan)
        hi = np.where(np.isfinite(w.vmax), w.vmax, np.nan)
        lo_f = np.nan_to_num(lo, nan=0.0)
        hi_f = np.nan_to_num(hi, nan=0.0)
        self._lo.setData(w.t, lo_f)
        self._hi.setData(w.t, hi_f)
        self._mean.setData(w.t, w.vmean)
        self.setXRange(w.t_end - seconds, w.t_end, padding=0)

    def update_ina(self, w: Window | None) -> None:
        if w is None:
            self._ina.setData([], [])
        else:
            self._ina.setData(w.t, w.vmean)
