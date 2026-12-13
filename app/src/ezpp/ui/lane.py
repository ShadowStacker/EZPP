"""Range lane: a thin timeline under the current plot.

Shows which range was in use when (LOW / MID / HIGH bands), red ticks where an
INA3221 cycle could not be used (measured during a range switch), dark red
where the DUT was switched off, and a marker where an overcurrent fault hit.
Its time axis is linked to the current plot.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PySide6.QtGui import QColor

from ezpp.protocol import RANGE_NAMES, EventKind

from . import theme

RANGE_COLORS = ("#3ddc84", "#5cb8ff", "#f5a524")  # LOW, MID, HIGH
AXIS_WIDTH = 64  # the current plot's left axis uses the same, so times line up


def _brush(color: str, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(alpha)
    return c


class RangeLane(pg.PlotWidget):
    def __init__(self) -> None:
        super().__init__(background=theme.BG)
        self.setFixedHeight(46)
        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.hideAxis("bottom")
        left = pi.getAxis("left")
        left.setWidth(AXIS_WIDTH)
        left.setTicks([[(0.55, "Range")]])
        left.setPen(pg.mkPen(theme.BORDER))
        left.setTextPen(pg.mkPen(theme.MUTED))
        self.setMouseEnabled(x=False, y=False)
        self.setYRange(0, 1, padding=0)
        pi.setContentsMargins(0, 0, 0, 0)

        self._bands = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[], brush=pg.mkBrush(None),
                                      pen=pg.mkPen(None))
        self._off = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[],
                                    brush=_brush(theme.RED, 90), pen=pg.mkPen(None))
        self._invalid = pg.ScatterPlotItem(symbol="|", size=14, pen=pg.mkPen(theme.RED, width=1.5))
        self._faults = pg.ScatterPlotItem(symbol="t", size=11, brush=pg.mkBrush(theme.RED),
                                          pen=pg.mkPen(None))
        for item in (self._bands, self._off, self._invalid, self._faults):
            self.addItem(item)
        self._labels: list[pg.TextItem] = []

    def _label(self, i: int) -> pg.TextItem:
        while len(self._labels) <= i:
            t = pg.TextItem(color=theme.BG, anchor=(0, 0.5))
            self.addItem(t)
            self._labels.append(t)
        return self._labels[i]

    def update_lane(self, session, t0: float, t1: float) -> None:
        """Draw the window [t0, t1] (seconds since stream start)."""
        hist = list(session.range_history)
        # Range bands, with their names where they are wide enough
        segs = []
        for i, (ts, r) in enumerate(hist):
            te = hist[i + 1][0] if i + 1 < len(hist) else t1
            a, b = max(ts, t0), min(te, t1)
            if b > a and 0 <= r < len(RANGE_NAMES):
                segs.append((a, b, r))
        n = len(segs)
        self._bands.setOpts(x0=[s[0] for s in segs], x1=[s[1] for s in segs],
                            y0=[0.2] * n, y1=[0.9] * n,
                            brushes=[_brush(RANGE_COLORS[s[2]], 150) for s in segs] or None)
        px_per_s = self.width() / max(t1 - t0, 1e-9)
        wide = [(a, RANGE_NAMES[r]) for a, b, r in segs if (b - a) * px_per_s > 44][:40]
        for i, (a, name) in enumerate(wide):
            lab = self._label(i)
            lab.setText(name)
            lab.setPos(a + 4 / px_per_s, 0.55)
            lab.setVisible(True)
        for lab in self._labels[len(wide):]:
            lab.setVisible(False)

        # DUT off periods and faults
        offs, faults = [], []
        off_since = None
        for m in session.marks:
            if m.kind == EventKind.DUT_POWER:
                if not m.a and off_since is None:
                    off_since = m.t
                elif m.a and off_since is not None:
                    offs.append((off_since, m.t))
                    off_since = None
            elif m.kind == EventKind.FAULT and t0 <= m.t <= t1:
                faults.append(m.t)
        if off_since is not None:
            offs.append((off_since, t1))
        offs = [(max(a, t0), min(b, t1)) for a, b in offs if b > t0 and a < t1]
        k = len(offs)
        self._off.setOpts(x0=[a for a, _ in offs], x1=[b for _, b in offs],
                          y0=[0.0] * k, y1=[0.2] * k)
        self._faults.setData(faults, [0.1] * len(faults))

        # Unusable INA cycles
        inv = np.fromiter(session.invalid_marks, dtype=np.float64)
        inv = inv[(inv >= t0) & (inv <= t1)]
        self._invalid.setData(inv, np.full(len(inv), 0.55))
        self.setXRange(t0, t1, padding=0)

    def clear_lane(self) -> None:
        self._bands.setOpts(x0=[], x1=[], y0=[], y1=[], brushes=None)
        self._off.setOpts(x0=[], x1=[], y0=[], y1=[])
        self._invalid.setData([], [])
        self._faults.setData([], [])
        for lab in self._labels:
            lab.setVisible(False)
