"""Compare window: two recordings, A and B, lined up on the same moment of
each cycle (core/compare.py), with their key figures and energy per state."""

from __future__ import annotations

import csv
import glob
import os
import time

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame, QHBoxLayout,
    QHeaderView, QLabel, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ezpp.core import compare
from ezpp.core import states as st_core
from ezpp.record.export import Exporter
from ezpp.record.reader import NotARecording, Recording

from . import theme

COLORS = {"A": theme.AMBER, "B": theme.BLUE}


class _Loaded:
    """A recording with what the comparison needs, computed once."""

    def __init__(self, path: str, rules, defs) -> None:
        self.path = path
        self.rec = Recording(path)
        self.ex = Exporter(self.rec, rules, defs)
        self.tl = self.ex.tl
        self._summaries: dict[tuple[float, float], dict] = {}
        self.name = self.rec.dut_name or os.path.splitext(os.path.basename(path))[0]

    def summary(self, times: list[float]) -> dict:
        """Over whole cycles (first to last alignment point) when there are
        two or more, so recordings that stop mid-cycle compare fairly;
        otherwise over the whole recording."""
        span = (times[0], times[-1]) if len(times) >= 2 else (0.0, self.rec.duration_s)
        if span not in self._summaries:
            self._summaries[span] = self.ex.summary(*span)
        return self._summaries[span]


class CompareWindow(QMainWindow):
    def __init__(self, folder: str, rules=None, state_defs=None, files: list[str] | None = None) -> None:
        super().__init__()
        self.setWindowTitle("EZPP — Compare recordings")
        self.resize(1400, 920)
        self.folder = folder
        self.rules = rules
        self.defs = state_defs or list(st_core.DEFAULT_STATES)
        self.loaded: dict[str, _Loaded | None] = {"A": None, "B": None}
        self.result: dict = {}

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        ll = QVBoxLayout(left)
        t = QLabel("RECORDINGS")
        t.setObjectName("cardTitle")
        ll.addWidget(t)
        self.list = QListWidget()
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        ll.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.as_a = QPushButton("Use as A")
        self.as_b = QPushButton("Use as B")
        self.open_btn = QPushButton("Open…")
        for w in (self.as_a, self.as_b, self.open_btn):
            row.addWidget(w)
        ll.addLayout(row)
        self.a_label = QLabel("A: —")
        self.b_label = QLabel("B: —")
        self.a_label.setStyleSheet(f"color: {COLORS['A']};")
        self.b_label.setStyleSheet(f"color: {COLORS['B']};")
        self.a_label.setWordWrap(True)
        self.b_label.setWordWrap(True)
        ll.addWidget(self.a_label)
        ll.addWidget(self.b_label)
        split.addWidget(left)

        right = QWidget()
        rl = QVBoxLayout(right)
        bar = QHBoxLayout()
        self.align = QComboBox()
        self.align.addItem("UART rule", "rule")
        for i in range(4):
            self.align.addItem(f"Marker M{i} ↑", f"marker:{i}")
        self.align.addItem("Trigger / captures", "trigger")
        self.align.addItem("Recording start", "start")
        self.rule = QComboBox()
        self.rule.addItems([r.name for r in rules.rules] if rules else ["tx-start"])
        self.cycles = QComboBox()
        self.cycles.addItem("Average of all cycles", False)
        self.cycles.addItem("Single cycle", True)
        self.pre = QDoubleSpinBox()
        self.pre.setRange(0, 600)
        self.pre.setDecimals(2)
        self.pre.setSuffix(" s before")
        self.pre.setValue(0.5)
        self.post = QDoubleSpinBox()
        self.post.setRange(0.01, 3600)
        self.post.setDecimals(2)
        self.post.setSuffix(" s after")
        self.post.setValue(3.0)
        self.log = QCheckBox("Log scale")
        self.log.setChecked(True)
        self.capacity = QDoubleSpinBox()
        self.capacity.setRange(1, 1e6)
        self.capacity.setValue(3000)
        self.capacity.setSuffix(" mAh")
        self.usable = QDoubleSpinBox()
        self.usable.setRange(1, 100)
        self.usable.setValue(80)
        self.usable.setSuffix(" %")
        for w in (QLabel("Align on"), self.align, self.rule, self.cycles, self.pre, self.post,
                  self.log, QLabel("Battery"), self.capacity, self.usable):
            bar.addWidget(w)
        bar.addStretch(1)
        rl.addLayout(bar)

        frame = QFrame()
        frame.setObjectName("card")
        fl = QVBoxLayout(frame)
        self.plot = pg.PlotWidget(background=theme.BG)
        pi = self.plot.getPlotItem()
        pi.showGrid(x=True, y=True, alpha=0.15)
        pi.setLabel("left", "Current", units="A")
        pi.setLabel("bottom", "Time from the alignment point", units="s")
        self.curves = {k: pi.plot(pen=pg.mkPen(c, width=1.6), name=k) for k, c in COLORS.items()}
        pi.addLegend(offset=(-10, 10))
        self.zero_line = pg.InfiniteLine(0, angle=90, pen=pg.mkPen(theme.MUTED, style=Qt.DashLine))
        pi.addItem(self.zero_line)
        fl.addWidget(self.plot)
        rl.addWidget(frame, 3)

        bottom = QHBoxLayout()
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Metric", "A", "B", "B vs A"])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        bottom.addWidget(self.table, 3)
        self.energy = pg.PlotWidget(background=theme.BG)
        self.energy.getPlotItem().setTitle("Share of the charge by state", color=theme.MUTED)
        self.energy.setMouseEnabled(x=False, y=False)
        bottom.addWidget(self.energy, 2)
        rl.addLayout(bottom, 2)
        foot = QHBoxLayout()
        self.note = QLabel("")
        self.note.setObjectName("hint")
        self.note.setWordWrap(True)
        self.export_btn = QPushButton("Export comparison (CSV + PNG)")
        foot.addWidget(self.note, 1)
        foot.addWidget(self.export_btn)
        rl.addLayout(foot)
        split.addWidget(right)
        split.setSizes([300, 1100])
        self.setCentralWidget(split)

        self.as_a.clicked.connect(lambda: self._use("A"))
        self.as_b.clicked.connect(lambda: self._use("B"))
        self.open_btn.clicked.connect(self._open)
        self.export_btn.clicked.connect(self._export)
        for w in (self.align, self.rule, self.cycles):
            w.currentIndexChanged.connect(self.recompute)
        for w in (self.pre, self.post, self.capacity, self.usable):
            w.editingFinished.connect(self.recompute)
        self.log.toggled.connect(lambda on: self.plot.getPlotItem().setLogMode(y=on))
        self.plot.getPlotItem().setLogMode(y=True)
        self._fill_list(files or [])
        if files and len(files) >= 2:
            self.set_files(files[0], files[1])

    # ------------------------------------------------------------ choosing
    def _fill_list(self, extra: list[str]) -> None:
        paths = sorted(glob.glob(os.path.join(self.folder, "*.h5")), key=os.path.getmtime,
                       reverse=True)[:200]
        for p in extra:
            if p not in paths:
                paths.insert(0, p)
        self.list.clear()
        for p in paths:
            it = QListWidgetItem(f"{os.path.basename(p)}\n    "
                                 f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(os.path.getmtime(p)))}"
                                 f" · {os.path.getsize(p) / 1e6:.1f} MB")
            it.setData(Qt.UserRole, p)
            self.list.addItem(it)

    def _open(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "Add recordings", self.folder,
                                                "EZPP recordings (*.h5)")
        if paths:
            self._fill_list(paths)

    def _use(self, which: str) -> None:
        it = self.list.currentItem()
        if it:
            self.set_file(which, it.data(Qt.UserRole))
            self.recompute()

    def set_file(self, which: str, path: str) -> None:
        old = self.loaded.get(which)
        if old is not None:
            old.rec.close()
        try:
            self.loaded[which] = _Loaded(path, self.rules, self.defs)
        except (NotARecording, OSError, KeyError) as e:
            self.loaded[which] = None
            QMessageBox.critical(self, "Could not open", str(e))
        ld = self.loaded[which]
        label = self.a_label if which == "A" else self.b_label
        label.setText(f"{which}: {ld.name} · {ld.rec.duration_s:.1f} s" if ld else f"{which}: —")

    def set_files(self, a: str, b: str) -> None:
        self.set_file("A", a)
        self.set_file("B", b)
        self.recompute()

    # ------------------------------------------------------------ computing
    def recompute(self) -> None:
        how = self.align.currentData()
        marker = 0
        if how.startswith("marker:"):
            how, marker = "marker", int(how.split(":")[1])
        self.rule.setVisible(how == "rule")
        figs, curves = {}, {}
        for k, ld in self.loaded.items():
            if ld is None:
                self.curves[k].setData([], [])
                continue
            times = compare.anchors(ld.rec, ld.tl, how, self.rule.currentText(), marker)
            al = compare.aligned(ld.rec, times, self.pre.value(), self.post.value(),
                                 single=self.cycles.currentData())
            curves[k] = al
            figs[k] = compare.figures(ld.name, ld.summary(times), al, times,
                                      self.capacity.value(), self.usable.value() / 100)
            y = np.where(al.mean > 0, al.mean, np.nan) if self.log.isChecked() else al.mean
            self.curves[k].setData(al.t, y, connect="finite")
        self.result = {"figures": figs, "aligned": curves}
        if len(figs) == 2:
            rows = compare.table(figs["A"], figs["B"])
            self.table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, v in enumerate(row):
                    item = QTableWidgetItem(v)
                    if c:
                        item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    self.table.setItem(r, c, item)
            self._energy_bars(figs)
            n = [len(curves[k].used) for k in ("A", "B")]
            self.note.setText(
                f"A: {n[0]} cycles, B: {n[1]} cycles averaged. The other figures are over whole "
                "cycles (first to last alignment point), or the whole recording if there is only "
                "one. " + self._advice(figs))
        else:
            self.table.setRowCount(0)
            self.note.setText("Pick a recording as A and one as B.")

    def _advice(self, figs) -> str:
        a = figs["A"].states
        tx = a.get("TX", (0, 0))[1]
        return (f"TX is {tx * 100:.0f}% of A's charge: sending less often or with shorter "
                "airtime saves the most." if tx > 0.5 else "")

    def _energy_bars(self, figs) -> None:
        pi = self.energy.getPlotItem()
        pi.clear()
        names = [d.name for d in self.defs] + ["Other"]
        colors = {d.name: d.color for d in self.defs} | {"Other": "#3a4250"}
        for y, k in ((1, "A"), (0, "B")):
            x0 = 0.0
            for n in names:
                share = figs[k].states.get(n, (0, 0))[1]
                if share <= 0:
                    continue
                pi.addItem(pg.BarGraphItem(x0=[x0], x1=[x0 + share * 100], y0=[y - 0.35],
                                           y1=[y + 0.35], brush=pg.mkBrush(colors.get(n, "#9aa4b2")),
                                           pen=pg.mkPen(theme.BG)))
                if share > 0.06:
                    t = pg.TextItem(n, color=theme.BG, anchor=(0, 0.5))
                    t.setPos(x0 + 0.5, y)
                    pi.addItem(t)
                x0 += share * 100
        pi.getAxis("left").setTicks([[(1, "A"), (0, "B")]])
        pi.setXRange(0, 100, padding=0)
        pi.setYRange(-0.6, 1.6, padding=0)
        pi.setLabel("bottom", "% of the charge")

    # ------------------------------------------------------------- export
    def _export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export comparison",
                                              os.path.join(self.folder, "comparison.csv"))
        if path:
            self.export(path)

    def export(self, path: str) -> list[str]:
        al = self.result.get("aligned", {})
        if len(al) != 2:
            return []
        a, b = al["A"], al["B"]
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["# EZPP comparison", f"A={self.loaded['A'].path}", f"B={self.loaded['B'].path}"])
            for row in compare.table(self.result["figures"]["A"], self.result["figures"]["B"]):
                w.writerow(["#", *row])
            w.writerow(["time_s", "A_current_A", "B_current_A"])
            for t, x, y in zip(a.t, a.mean, b.mean):
                w.writerow([f"{t:.6f}", f"{x:.7g}", f"{y:.7g}"])
        png = os.path.splitext(path)[0] + ".png"
        self.centralWidget().grab().save(png)
        self.statusBar().showMessage(f"Exported {os.path.basename(path)} and {os.path.basename(png)}",
                                     15000)
        return [path, png]

    def closeEvent(self, event) -> None:
        for ld in self.loaded.values():
            if ld is not None:
                ld.rec.close()
        super().closeEvent(event)
