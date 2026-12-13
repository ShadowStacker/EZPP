"""Export dialog (from the recording viewer): what, in which format, how."""

from __future__ import annotations

import importlib.util
import os

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QProgressDialog,
    QRadioButton, QVBoxLayout,
)

from ezpp.record.export import Exporter, TableOptions

FORMATS = [("csv", "CSV", "Excel, LibreOffice, any tool"),
           ("parquet", "Parquet", "pandas / Polars, DuckDB; small and fast"),
           ("json", "Summary JSON", "averages, totals, states; for scripts and CI"),
           ("png", "Plot image", "PNG (2×) or SVG, for reports"),
           ("uart", "UART log", ".txt with the current at each line"),
           ("h5", "Trimmed .h5", "opens here again; raw data + calibration")]
EXT = {"csv": ".csv", "parquet": ".parquet", "json": ".json", "png": ".png", "uart": ".txt",
       "h5": ".h5"}
ROWS = [("1ms", "1 kHz · mean + min/max"), ("full", "Full rate (every sample)"),
        ("1s", "1 row per second"), ("states", "1 row per state stretch")]


def have_parquet() -> bool:
    return importlib.util.find_spec("pyarrow") is not None


class ExportDialog(QDialog):
    def __init__(self, viewer, parent=None) -> None:
        super().__init__(parent or viewer)
        self.viewer = viewer
        rec = viewer.rec
        self.setWindowTitle("Export")
        lay = QVBoxLayout(self)

        # Scope
        box = QFrame()
        box.setObjectName("card")
        g = QHBoxLayout(box)
        g.addWidget(QLabel("WHAT"))
        self.scope = QButtonGroup(self)
        t0, t1 = viewer.view_range()
        sel = viewer.selection_range()
        caps = rec.captures()
        scopes = [("all", f"Whole recording ({rec.duration_s:.1f} s)", True),
                  ("view", f"Visible window ({max(t1, 0) - max(t0, 0):.3g} s)", True),
                  ("sel", "Selection A → B" + (f" ({sel[1] - sel[0]:.3g} s)" if sel else ""), bool(sel)),
                  ("caps", f"Each capture, own file ({len(caps)})", bool(caps))]
        for i, (key, label, ok) in enumerate(scopes):
            b = QRadioButton(label)
            b.setEnabled(ok)
            b.setProperty("key", key)
            self.scope.addButton(b, i)
            g.addWidget(b)
        (self.scope.button(2) if sel else self.scope.button(0)).setChecked(True)
        lay.addWidget(box)

        # Format
        box = QFrame()
        box.setObjectName("card")
        g = QGridLayout(box)
        g.addWidget(QLabel("FORMAT"), 0, 0)
        self.fmt = QButtonGroup(self)
        for i, (key, label, desc) in enumerate(FORMATS):
            b = QRadioButton(f"{label}  —  {desc}")
            b.setProperty("key", key)
            if key == "parquet" and not have_parquet():
                b.setEnabled(False)
                b.setText(b.text() + "  (pip install pyarrow)")
            if key == "uart" and not rec.f["uart/lines"].shape[0]:
                b.setEnabled(False)
            self.fmt.addButton(b, i)
            g.addWidget(b, 1 + i // 2, i % 2)
        self.fmt.button(0).setChecked(True)
        lay.addWidget(box)

        # Table options
        self.table_box = QFrame()
        self.table_box.setObjectName("card")
        g = QGridLayout(self.table_box)
        self.rows = QComboBox()
        for key, label in ROWS:
            self.rows.addItem(label, key)
        self.time = QComboBox()
        for key, label in (("seconds", "Seconds from start"), ("iso", "ISO 8601 clock time"),
                           ("unix", "Unix time")):
            self.time.addItem(label, key)
        self.units = QComboBox()
        for key, label in (("si", "SI (A, V, W, Ah)"), ("milli", "mA, V, mW, mAh"),
                           ("micro", "µA, V, µW, µAh")):
            self.units.addItem(label, key)
        self.delim = QComboBox()
        for key, label in ((",", "Comma ,"), (";", "Semicolon ; (EU Excel)"), ("\t", "Tab")):
            self.delim.addItem(label, key)
        for r, (label, w) in enumerate((("Rows", self.rows), ("Time column", self.time),
                                        ("Units", self.units), ("Delimiter", self.delim))):
            g.addWidget(QLabel(label), r, 0)
            g.addWidget(w, r, 1)
        self.checks = {}
        for i, (key, label) in enumerate((("minmax", "Min / max per row"),
                                          ("voltage", "Voltage + power"),
                                          ("range_state", "Range + state"),
                                          ("markers", "Markers M0–M3"),
                                          ("charge", "Running charge"),
                                          ("header", "# metadata header"),
                                          ("events_file", "Events as a second file"))):
            c = QCheckBox(label)
            c.setChecked(True)
            self.checks[key] = c
            g.addWidget(c, i % 4, 2 + i // 4)
        lay.addWidget(self.table_box)

        # Summary / image options
        row = QHBoxLayout()
        self.capacity = QDoubleSpinBox()
        self.capacity.setRange(0, 1e6)
        self.capacity.setSuffix(" mAh")
        self.capacity.setValue(3000)
        self.usable = QDoubleSpinBox()
        self.usable.setRange(1, 100)
        self.usable.setSuffix(" % usable")
        self.usable.setValue(80)
        self.svg = QCheckBox("SVG instead of PNG")
        self.json_row = [QLabel("Battery"), self.capacity, self.usable]
        for w in (*self.json_row, self.svg):
            row.addWidget(w)
        row.addStretch(1)
        lay.addLayout(row)

        self.estimate = QLabel("")
        self.estimate.setObjectName("hint")
        lay.addWidget(self.estimate)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Export…")
        buttons.accepted.connect(self.run)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        for grp in (self.scope, self.fmt):
            grp.buttonToggled.connect(lambda *_: self._changed())
        self.rows.currentIndexChanged.connect(self._changed)
        self._changed()
        self.last_files: list[str] = []

    # --------------------------------------------------------------- state
    def scope_key(self) -> str:
        return self.scope.checkedButton().property("key")

    def format_key(self) -> str:
        return self.fmt.checkedButton().property("key")

    def spans(self) -> list[tuple[float, float, str]]:
        """(t0, t1, file suffix) for each file to write."""
        rec = self.viewer.rec
        k = self.scope_key()
        if k == "all":
            return [(0.0, rec.duration_s, "")]
        if k == "view":
            t0, t1 = self.viewer.view_range()
            return [(max(t0, 0.0), min(t1, rec.duration_s), "_view")]
        if k == "sel":
            a, b = self.viewer.selection_range()
            return [(a, b, "_selection")]
        return [(a, b, f"_cap{i + 1:02d}") for i, (a, b, _, _) in enumerate(rec.captures())]

    def options(self) -> TableOptions:
        return TableOptions(rows=self.rows.currentData(), time=self.time.currentData(),
                            units=self.units.currentData(), delimiter=self.delim.currentData(),
                            **{k: c.isChecked() for k, c in self.checks.items()})

    def _changed(self) -> None:
        f = self.format_key()
        self.table_box.setVisible(f in ("csv", "parquet"))
        for w in self.json_row:
            w.setVisible(f == "json")
        self.svg.setVisible(f == "png")
        total = sum(b - a for a, b, _ in self.spans())
        rate = self.viewer.rec.rate_hz
        rows = {"1ms": total * 1e3, "full": total * rate, "1s": total, "states": total * 2}
        if f in ("csv", "parquet"):
            n = rows[self.rows.currentData()]
            per = 90 if f == "csv" else 30
            self.estimate.setText(f"About {n:,.0f} rows, {n * per / 1e6:.1f} MB.")
        elif f == "h5":
            self.estimate.setText(f"About {total * 0.1:.1f} MB.")
        elif f == "png" and self.scope_key() == "caps":
            self.estimate.setText("One image per capture.")
        else:
            self.estimate.setText("")

    # ----------------------------------------------------------------- run
    def choose_path(self) -> str | None:
        rec = self.viewer.rec
        ext = ".svg" if self.format_key() == "png" and self.svg.isChecked() else EXT[self.format_key()]
        if self.format_key() == "json":
            ext = "_summary.json"
        base = os.path.splitext(rec.path)[0] + self.spans()[0][2] + ext
        path, _ = QFileDialog.getSaveFileName(self, "Export to", base)
        return path or None

    def run(self, path: str | None = None) -> list[str]:
        path = path or self.choose_path()
        if not path:
            return []
        spans = self.spans()
        progress = QProgressDialog("Exporting…", "", 0, 100, self)
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(400)

        def tick(frac: float) -> None:
            progress.setValue(int(frac * 100))
            QApplication.processEvents()

        ex = Exporter(self.viewer.rec, self.viewer.rules, self.viewer.state_defs, tick)
        f = self.format_key()
        files: list[str] = []
        try:
            for t0, t1, suffix in spans:
                p = path
                if len(spans) > 1:
                    root, ext = os.path.splitext(path)
                    p = root.replace(spans[0][2], "") + suffix + ext
                if f == "csv":
                    files += ex.csv(p, t0, t1, self.options())
                elif f == "parquet":
                    files.append(ex.parquet(p, t0, t1, self.options()))
                elif f == "json":
                    files.append(ex.summary_json(p, t0, t1, capacity_mAh=self.capacity.value(),
                                                 usable=self.usable.value() / 100))
                elif f == "uart":
                    files.append(ex.uart_txt(p, t0, t1))
                elif f == "h5":
                    files.append(ex.trimmed_h5(p, t0, t1))
                else:
                    files.append(self.viewer.save_image(p, t0, t1))
        except (OSError, ValueError, ImportError) as e:
            progress.close()
            QMessageBox.critical(self, "Export failed", str(e))
            return files
        progress.close()
        self.last_files = files
        self.viewer.statusBar().showMessage(
            "Exported " + ", ".join(os.path.basename(x) for x in files[:4])
            + (f" and {len(files) - 4} more" if len(files) > 4 else ""), 15000)
        self.accept()
        return files
