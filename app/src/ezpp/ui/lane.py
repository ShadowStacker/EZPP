"""Range lane: a thin timeline under the current plot.

Shows which range was in use when (LOW / MID / HIGH bands), red ticks where an
INA3221 cycle could not be used (measured during a range switch), dark red
where the DUT was switched off, and a marker where an overcurrent fault hit.
Its time axis is linked to the current plot. EventLanes (below it) shows the
DUT's serial log, the marker inputs and LTC4150 ticks.
"""

from __future__ import annotations

import bisect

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


def _t(entry) -> float:
    return entry.t


def _t0(item) -> float:
    return item[0]


RULE_COLOR = "#b78cff"
MARKER_COLOR = "#3ddc84"
ROW_PX = 20


class EventLanes(pg.PlotWidget):
    """Lanes under the range lane: the DUT's serial log (a tick per line, the
    rule name where a UART rule matched), one digital trace per marker input,
    and LTC4150 ticks. Only the lanes with something to show are drawn."""

    def __init__(self) -> None:
        super().__init__(background=theme.BG)
        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.hideAxis("bottom")
        left = pi.getAxis("left")
        left.setWidth(AXIS_WIDTH)
        left.setPen(pg.mkPen(theme.BORDER))
        left.setTextPen(pg.mkPen(theme.MUTED))
        self.setMouseEnabled(x=False, y=False)
        pi.setContentsMargins(0, 0, 0, 0)
        self._lines = pg.ScatterPlotItem(symbol="|", size=9, pen=pg.mkPen("#5b6472", width=1))
        self._hits = pg.ScatterPlotItem(symbol="|", size=15, pen=pg.mkPen(RULE_COLOR, width=2))
        self._ltc = pg.ScatterPlotItem(symbol="d", size=9, brush=pg.mkBrush(theme.AMBER),
                                       pen=pg.mkPen(None))
        self._markers = [pg.PlotDataItem(pen=pg.mkPen(MARKER_COLOR, width=1.5)) for _ in range(4)]
        for item in (self._lines, self._hits, self._ltc, *self._markers):
            self.addItem(item)
        self._labels: list[pg.TextItem] = []
        self._rows: tuple = ()
        self.setVisible(False)

    def _label(self, i: int) -> pg.TextItem:
        while len(self._labels) <= i:
            t = pg.TextItem(color=RULE_COLOR, anchor=(0, 0.5))
            self.addItem(t)
            self._labels.append(t)
        return self._labels[i]

    def _layout(self, rows: tuple) -> None:
        """rows: lane keys top to bottom, e.g. ('uart', 0, 2, 'ltc')."""
        key = (rows, tuple(self._marker_names))
        if key == self._rows:
            return
        self._rows = key
        names = {"uart": "UART", "ltc": "LTC"}
        n = len(rows)
        ticks = []
        for k, key in enumerate(rows):
            y = n - 1 - k + 0.5
            ticks.append((y, names.get(key, self._marker_names[key] if isinstance(key, int) else "")))
        self.getPlotItem().getAxis("left").setTicks([ticks])
        self.setYRange(0, max(n, 1), padding=0)
        self.setFixedHeight(ROW_PX * n + 4)
        self.setVisible(n > 0)

    def update_lanes(self, session, t0: float, t1: float) -> None:
        self._marker_names = [
            f"M{i}" if nm == f"M{i}" else f"M{i} {nm}"[:9] for i, nm in enumerate(session.marker_names)]
        uart = session.uart.snapshot() if (session.uart_on or len(session.uart)) else []
        uart = uart[bisect.bisect_left(uart, t0, key=_t):bisect.bisect_right(uart, t1, key=_t)]
        markers = [i for i in range(4)
                   if session.marker_mask & (1 << i) or session.marker_history[i]]
        ticks = list(session.ltc_ticks)
        rows = (("uart",) if session.uart_on or uart else ()) + tuple(markers) \
            + (("ltc",) if ticks else ())
        self._layout(rows)
        n = len(rows)
        y_of = {key: n - 1 - k for k, key in enumerate(rows)}
        px_per_s = self.width() / max(t1 - t0, 1e-9)

        # Serial log: grey tick per line, rule names where rules matched
        if "uart" in y_of:
            y = y_of["uart"] + 0.5
            ts = np.array([e.t for e in uart])
            self._lines.setData(ts, np.full(len(ts), y))
            all_hits = list(session.rule_hits)
            lo = bisect.bisect_left(all_hits, t0, key=_t0)
            hits = [(t, r) for t, r, _ in all_hits[lo:bisect.bisect_right(all_hits, t1, key=_t0)]]
            self._hits.setData([t for t, _ in hits], [y] * len(hits))
            shown, last_px = 0, -1e9
            for t, rule in hits:
                px = (t - t0) * px_per_s
                if px - last_px < 8 + 7 * len(rule) or shown >= 40:
                    continue  # would overlap the previous label
                lab = self._label(shown)
                lab.setText(rule)
                lab.setPos(t + 3 / px_per_s, y)
                lab.setVisible(True)
                shown += 1
                last_px = px
            for lab in self._labels[shown:]:
                lab.setVisible(False)
        else:
            self._lines.setData([], [])
            self._hits.setData([], [])
            for lab in self._labels:
                lab.setVisible(False)

        # Marker inputs: digital traces
        for i, item in enumerate(self._markers):
            if i not in y_of:
                item.setData([], [])
                continue
            base = y_of[i]
            hist = list(session.marker_history[i])
            xs, ys = [], []
            for j, (ts_, lvl) in enumerate(hist):
                te = hist[j + 1][0] if j + 1 < len(hist) else t1
                a, b = max(ts_, t0), min(te, t1)
                if b < a:
                    continue
                yy = base + (0.75 if lvl else 0.25)
                xs += [a, b]
                ys += [yy, yy]
            item.setData(xs, ys)

        # LTC4150 ticks
        if "ltc" in y_of:
            tt = [t for t, _ in ticks if t0 <= t <= t1]
            self._ltc.setData(tt, [y_of["ltc"] + 0.5] * len(tt))
        else:
            self._ltc.setData([], [])
        self.setXRange(t0, t1, padding=0)

    def clear_lanes(self) -> None:
        for item in (self._lines, self._hits, self._ltc, *self._markers):
            item.setData([], [])
        for lab in self._labels:
            lab.setVisible(False)


class StateLane(pg.PlotWidget):
    """Power states (core/states.py) as coloured bands with their names."""

    def __init__(self) -> None:
        super().__init__(background=theme.BG)
        self.setFixedHeight(26)
        pi = self.getPlotItem()
        pi.setMenuEnabled(False)
        pi.hideButtons()
        pi.hideAxis("bottom")
        left = pi.getAxis("left")
        left.setWidth(AXIS_WIDTH)
        left.setTicks([[(0.5, "State")]])
        left.setPen(pg.mkPen(theme.BORDER))
        left.setTextPen(pg.mkPen(theme.MUTED))
        self.setMouseEnabled(x=False, y=False)
        self.setYRange(0, 1, padding=0)
        pi.setContentsMargins(0, 0, 0, 0)
        self._bands = pg.BarGraphItem(x0=[], x1=[], y0=[], y1=[], brush=pg.mkBrush(None),
                                      pen=pg.mkPen(None))
        self.addItem(self._bands)
        self._labels: list[pg.TextItem] = []

    def _label(self, i: int) -> pg.TextItem:
        while len(self._labels) <= i:
            t = pg.TextItem(color=theme.BG, anchor=(0, 0.5))
            self.addItem(t)
            self._labels.append(t)
        return self._labels[i]

    def update_states(self, segs: list[tuple[float, float, int]], defs, t0: float, t1: float) -> None:
        segs = [(max(a, t0), min(b, t1), k) for a, b, k in segs if b > t0 and a < t1 and k >= 0]
        n = len(segs)
        self._bands.setOpts(x0=[s[0] for s in segs], x1=[s[1] for s in segs], y0=[0.1] * n,
                            y1=[0.9] * n,
                            brushes=[_brush(defs[s[2]].color, 170) for s in segs] or None)
        px = self.width() / max(t1 - t0, 1e-9)
        wide = [(a, defs[k].name) for a, b, k in segs if (b - a) * px > 8 + 7 * len(defs[k].name)][:40]
        for i, (a, name) in enumerate(wide):
            lab = self._label(i)
            lab.setText(name)
            lab.setPos(a + 3 / px, 0.5)
            lab.setVisible(True)
        for lab in self._labels[len(wide):]:
            lab.setVisible(False)
        self.setXRange(t0, t1, padding=0)
