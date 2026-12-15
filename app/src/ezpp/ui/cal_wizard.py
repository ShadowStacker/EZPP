"""Calibration wizard: six steps from zero offsets to saving in the device's
EEPROM (the procedure itself is ezpp.device.calibrate.Calibrator)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ezpp.core.calibration import RANGE_STEPS, parse_reading
from ezpp.device.calibrate import Calibrator
from ezpp.device.session import CommandError, DeviceSession

from . import theme


def fmt_A(a: float) -> str:
    if a is None or not math.isfinite(a):
        return "—"
    x = abs(a)
    if x >= 1:
        return f"{a:.4f} A"
    if x >= 1e-3:
        return f"{a * 1e3:.4g} mA"
    return f"{a * 1e6:.3g} µA"


def fmt_pct(e: float) -> str:
    return "—" if e is None or not math.isfinite(e) else f"{e * 100:+.2f}%"


@dataclass
class Step:
    title: str
    sub: str
    body: str
    wiring: str
    dmm_label: str        # "" = no multimeter input
    unit: str             # "A" or "V"
    seconds: float        # measuring time; 0 = nothing to measure
    sim_load_mA: tuple    # suggested simulated loads (simulator only)


STEPS = [
    Step("Zero offsets", "DUT power off",
         "Leave the DUT connected but switched off (the wizard switches it off if the DUT "
         "power switch is fitted; otherwise disconnect it). The profiler records the offset "
         "of every INA3221 channel and the ACS724 for 5 seconds. This also cancels the "
         "INA3221's own input current. Optionally type in the supply voltage your multimeter "
         "shows at the profiler's output, to calibrate the DUT voltage.",
         "Supply → Profiler IN → OUT → (nothing connected, or DUT switched off)",
         "Supply voltage (optional)", "V", 5.0, (0,)),
    Step("LOW range", "10 Ω shunt · up to ~8 mA",
         "Connect a resistor as the load, with your multimeter in series on its mA range: "
         "about 3 mA and 8 mA are good points (at 3.3 V: 1 kΩ and 390 Ω, 0.1 %). Type in what "
         "the multimeter shows, then Measure. The range is locked to LOW during this step.",
         "Supply → Profiler IN → OUT → Multimeter (series, mA) → Load → GND",
         "Multimeter reads", "A", 2.0, (3.3, 8)),
    Step("MID range", "1 Ω shunt · up to ~100 mA",
         "Same wiring, larger loads: about 33 mA and 70 mA (at 3.3 V: 100 Ω and 47 Ω). The "
         "10 Ω shunt is bypassed and the 1 Ω shunt is measured.",
         "Supply → Profiler IN → OUT → Multimeter (series, mA) → Load → GND",
         "Multimeter reads", "A", 2.0, (33, 70)),
    Step("HIGH range", "0.1 Ω shunt · up to ~1 A",
         "Use about 150 mA (22 Ω, at least 1 W) and, if you can, a larger point, keeping each "
         "short so the resistor does not heat up. Both bypass FETs are on; move the "
         "multimeter to its A range if its mA range stops at 200 mA.",
         "Supply → Profiler IN → OUT → Multimeter (series, A) → Load → GND",
         "Multimeter reads", "A", 2.0, (150, 400)),
    Step("ACS724", "automatic",
         "No new wiring. The ACS724's zero and sensitivity are fitted to the zero step and "
         "every point measured above (the more current the better). During capture its "
         "offset keeps tracking the INA3221 automatically.",
         "from the steps before", "", "A", 0.0, ()),
    Step("Review & save", "write to the device",
         "Check the new values, then save them to the device's EEPROM. The device keeps "
         "sending raw readings; the app applies the calibration, and recordings store it, "
         "so old recordings can be reprocessed.",
         "", "", "A", 0.0, ()),
]


class CalibrationWizard(QDialog):
    saved = Signal()
    time_scale = 1.0   # tests shorten the measuring time

    def __init__(self, session: DeviceSession, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Calibration")
        self.resize(1080, 700)
        self.session = session
        self.cal = Calibrator(session)
        self.is_sim = session.descriptor.get("board") == "simulator"
        self._used_sim_load = False
        self._step = 0
        self._measuring: tuple[float, Step] | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._poll_measure)
        self._build()
        try:
            self.cal.begin()
        except (CommandError, TimeoutError) as e:
            self._status(f"Could not start the stream: {e}", error=True)
        self.go(0)

    # ---------------------------------------------------------------- layout
    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setSpacing(16)
        self.steps = QListWidget()
        self.steps.setObjectName("steps")
        self.steps.setFixedWidth(240)
        for i, s in enumerate(STEPS):
            item = QListWidgetItem(f"{i + 1}  {s.title}\n    {s.sub}")
            item.setSizeHint(QSize(220, 54))
            self.steps.addItem(item)
        self.steps.currentRowChanged.connect(self.go)
        left = QVBoxLayout()
        left.addWidget(self.steps, 1)
        self.cal_info = QLabel("")
        self.cal_info.setObjectName("hint")
        self.cal_info.setWordWrap(True)
        left.addWidget(self.cal_info)
        root.addLayout(left)

        page = QVBoxLayout()
        page.setSpacing(10)
        self.num = QLabel("")
        self.num.setObjectName("cardTitle")
        self.title = QLabel("")
        self.title.setObjectName("wizTitle")
        self.body = QLabel("")
        self.body.setWordWrap(True)
        self.body.setObjectName("wizBody")
        self.wiring = QLabel("")
        self.wiring.setObjectName("wiring")
        for w in (self.num, self.title, self.body, self.wiring):
            page.addWidget(w)

        # Simulator helper: a "reference resistor" without hardware
        self.sim_row = QWidget()
        sr = QHBoxLayout(self.sim_row)
        sr.setContentsMargins(0, 0, 0, 0)
        sr.addWidget(QLabel("Simulator: load"))
        self.sim_load = QLineEdit()
        self.sim_load.setFixedWidth(90)
        self.sim_load.setPlaceholderText("mA")
        self.sim_set = QPushButton("Set load")
        sr.addWidget(self.sim_load)
        sr.addWidget(self.sim_set)
        hint = QLabel("(no hardware: sets a constant load and fills in the 'multimeter')")
        hint.setObjectName("hint")
        sr.addWidget(hint)
        sr.addStretch(1)
        page.addWidget(self.sim_row)
        self.sim_set.clicked.connect(self._set_sim_load)

        row = QHBoxLayout()
        self.dmm_label = QLabel("")
        self.dmm = QLineEdit()
        self.dmm.setFixedWidth(160)
        self.measure_btn = QPushButton("Measure")
        self.measure_btn.setObjectName("primary")
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(6)
        self.progress.setVisible(False)
        row.addWidget(self.dmm_label)
        row.addWidget(self.dmm)
        row.addWidget(self.measure_btn)
        row.addWidget(self.progress, 1)
        page.addLayout(row)
        self.measure_btn.clicked.connect(self._start_measure)
        self.dmm.returnPressed.connect(self._start_measure)

        self.reading = QLabel("")
        self.reading.setObjectName("chargeCell")
        page.addWidget(self.reading)

        self.table = QTableWidget(0, 5)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        page.addWidget(self.table, 1)
        self.fit = QLabel("")
        self.fit.setObjectName("chargeCell")
        page.addWidget(self.fit)

        note_row = QHBoxLayout()
        self.note_label = QLabel("Note (stored with it)")
        self.note = QLineEdit(self.cal.note)
        self.note.setMaxLength(31)
        self.note.setPlaceholderText("e.g. the multimeter used")
        self.note.textChanged.connect(lambda t: setattr(self.cal, "note", t))
        note_row.addWidget(self.note_label)
        note_row.addWidget(self.note, 1)
        page.addLayout(note_row)

        self.status = QLabel("")
        self.status.setWordWrap(True)
        page.addWidget(self.status)

        nav = QHBoxLayout()
        self.remove_btn = QPushButton("Remove point")
        self.defaults_btn = QPushButton("Reset to nominal…")
        self.back_btn = QPushButton("Back")
        self.next_btn = QPushButton("Next")
        self.next_btn.setObjectName("primary")
        self.close_btn = QPushButton("Close")
        nav.addWidget(self.remove_btn)
        nav.addWidget(self.defaults_btn)
        nav.addStretch(1)
        for b in (self.close_btn, self.back_btn, self.next_btn):
            nav.addWidget(b)
        page.addLayout(nav)
        self.remove_btn.clicked.connect(self._remove_point)
        self.defaults_btn.clicked.connect(self._reset_defaults)
        self.back_btn.clicked.connect(lambda: self.go(self._step - 1))
        self.next_btn.clicked.connect(self._next)
        self.close_btn.clicked.connect(self.reject)
        root.addLayout(page, 1)

    # ------------------------------------------------------------ navigation
    def go(self, i: int) -> None:
        if not 0 <= i < len(STEPS) or self._measuring:
            self.steps.blockSignals(True)
            self.steps.setCurrentRow(self._step)
            self.steps.blockSignals(False)
            return
        self._step = i
        st = STEPS[i]
        self.steps.blockSignals(True)
        self.steps.setCurrentRow(i)
        self.steps.blockSignals(False)
        self.num.setText(f"STEP {i + 1} OF {len(STEPS)}")
        self.title.setText(st.title)
        self.body.setText(st.body)
        self.wiring.setText(st.wiring)
        self.wiring.setVisible(bool(st.wiring))
        has_measure = st.seconds > 0
        for w in (self.dmm_label, self.dmm, self.measure_btn):
            w.setVisible(has_measure)
        self.dmm_label.setText(st.dmm_label)
        self.dmm.clear()
        self.dmm.setPlaceholderText("e.g. 4.012 V" if st.unit == "V" else "e.g. 3.297 mA")
        self.measure_btn.setText(f"Measure ({st.seconds:g} s)")
        self.sim_row.setVisible(self.is_sim and has_measure)
        if st.sim_load_mA:
            self.sim_load.setText(f"{st.sim_load_mA[0]:g}")
        self.remove_btn.setVisible(i in (1, 2, 3))
        self.defaults_btn.setVisible(i == len(STEPS) - 1)
        self.note_label.setVisible(i == len(STEPS) - 1)
        self.note.setVisible(i == len(STEPS) - 1)
        self.back_btn.setEnabled(i > 0)
        self.next_btn.setText("Save to device" if i == len(STEPS) - 1 else "Next")
        self.reading.setText("")
        self._status("")
        try:
            if i == 0:
                self.cal.prepare_zero()
                if self.is_sim:
                    self._set_sim_load()
            elif i in (1, 2, 3):
                self.cal.prepare_range(i - 1)
        except (CommandError, TimeoutError) as e:
            self._status(f"Error: {e}", error=True)
        self._refresh()

    def _next(self) -> None:
        if self._step == len(STEPS) - 1:
            self._save()
        else:
            self.go(self._step + 1)

    # ------------------------------------------------------------- measuring
    def _set_sim_load(self) -> None:
        try:
            ma = float(self.sim_load.text().replace(",", ".") or 0)
            self.session.command("SIM:WAVE OFF")
            self.session.command(f"SIM:LOAD {ma:g}")
        except (ValueError, CommandError, TimeoutError) as e:
            self._status(f"Error: {e}", error=True)
            return
        self._used_sim_load = True
        if STEPS[self._step].unit == "V":
            self.dmm.setText("4.000 V")   # the simulated supply
        else:
            self.dmm.setText(f"{ma:g} mA")

    def _start_measure(self) -> None:
        if self._measuring:
            return
        st = STEPS[self._step]
        ref = None
        text = self.dmm.text().strip()
        if text:
            try:
                ref = parse_reading(text, st.unit, "" if st.unit == "V" else "m")
            except ValueError:
                self._status(f"Could not read {text!r} as a {'voltage' if st.unit == 'V' else 'current'}",
                             error=True)
                return
        elif self._step != 0:
            self._status("Type in what the multimeter shows first.", error=True)
            return
        if self._step != 0 and ref is not None and ref <= 0:
            self._status("The reference current must be above 0.", error=True)
            return
        self._ref = ref
        try:
            self.cal.start_measure()
        except Exception as e:  # noqa: BLE001
            self._status(f"Error: {e}", error=True)
            return
        self._measuring = (time.monotonic(), st)
        self.progress.setValue(0)
        self.progress.setVisible(True)
        for w in (self.measure_btn, self.next_btn, self.back_btn, self.dmm):
            w.setEnabled(False)
        self._status("Measuring…")
        self._timer.start()

    def _poll_measure(self) -> None:
        if not self._measuring:
            return
        t0, st = self._measuring
        frac = (time.monotonic() - t0) / (st.seconds * self.time_scale)
        self.progress.setValue(int(min(frac, 1) * 100))
        if frac < 1:
            return
        self._timer.stop()
        self._measuring = None
        self.progress.setVisible(False)
        for w in (self.measure_btn, self.next_btn, self.dmm):
            w.setEnabled(True)
        self.back_btn.setEnabled(self._step > 0)
        try:
            m = self.cal.finish_measure()
            if self._step == 0:
                self.cal.set_zero(m, self._ref)
                self._status("Zero stored.", ok=True)
            else:
                rng = self._step - 1
                p = self.cal.add_point(rng, self._ref, m)
                self.dmm.clear()
                ina_b, ina_a, _, _ = self.cal.errors(p)
                self._status(f"Point stored: error {fmt_pct(ina_b)} → {fmt_pct(ina_a)} after the fit.",
                             ok=True)
        except RuntimeError as e:
            self._status(str(e), error=True)
        self._refresh()

    def _remove_point(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        pts = self.cal.points_for(self._step - 1)
        for r in reversed(rows):
            if r < len(pts):
                self.cal.remove_point(pts[r])
        self._refresh()

    # --------------------------------------------------------------- display
    def _set_table(self, headers: list[str], rows: list[list[str]]) -> None:
        self.table.clear()
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                item = QTableWidgetItem(text)
                if c:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Stretch)

    def _refresh(self) -> None:
        cal = self.cal
        new = cal.result()
        i = self._step
        s = self.session
        # Step list marks
        done = [cal.zero is not None] + [bool(cal.points_for(r)) for r in range(3)] + \
            [cal.zero is not None and bool(cal.points), False]
        for k, st in enumerate(STEPS):
            mark = "✓" if done[k] else str(k + 1)
            self.steps.item(k).setText(f"{mark}  {st.title}\n    {st.sub}")
        self.cal_info.setText(f"Present calibration: {s.calibration_summary()}.\n"
                              "Steps you skip keep their present values.")

        if i == 0:
            z = cal.zero
            rows = []
            if z is not None:
                for ch in (3, 2, 1):
                    name = {3: "CH3 (10 Ω, LOW)", 2: "CH2 (1 Ω, MID)", 1: "CH1 (0.1 Ω, HIGH)"}[ch]
                    rows.append([name, fmt_A(z.ina_mean(ch, 0)), fmt_A(z.ina_std(ch, 0)),
                                 fmt_A(new.ina_offset_A[ch - 1])])
                rows.append(["ACS724 output (at 5 V)", f"{z.acs.mean:.4f} V",
                             f"{z.acs.std * 1e3:.1f} mV", f"zero {new.acs_zero_V:.4f} V"])
                if z.vbus.n:
                    ref = f"gain {new.vbus_gain:.4f}" if cal.vbus_ref_V else "not calibrated"
                    rows.append(["DUT voltage (bus)", f"{z.vbus.mean:.3f} V", "", ref])
                self.reading.setText(f"Measured {z.seconds:.1f} s · {z.acs.n:,} ACS724 samples")
            self._set_table(["Channel", "Reads at 0 A", "Noise σ", "New offset"], rows)
            self.fit.setText("")
        elif i in (1, 2, 3):
            rng = i - 1
            ch = RANGE_STEPS[rng]
            rows = []
            for p in cal.points_for(rng):
                ina_b, ina_a, _, _ = cal.errors(p, new)
                rows.append([fmt_A(p.ref_A), fmt_A(cal.old.ina_amps(ch, p.m.ina_mean(ch, rng))),
                             fmt_A(p.m.ina_std(ch, rng)), fmt_pct(ina_b), fmt_pct(ina_a)])
            self._set_table(["Multimeter", f"Profiler (CH{ch})", "Noise σ", "Error before",
                             "Error after"], rows)
            pts = cal.points_for(rng)
            if pts:
                self.fit.setText(f"CH{ch}: gain {new.ina_gain[ch - 1]:.5f} · offset "
                                 f"{fmt_A(new.ina_offset_A[ch - 1])}")
            else:
                self.fit.setText("No points yet: this range keeps its present gain.")
        elif i == 4:
            rows = []
            if cal.zero is not None:
                rows.append(["0 (zero step)", f"{cal.zero.acs.mean:.4f} V",
                             fmt_A(cal.old.acs_amps(cal.zero.acs.mean)),
                             fmt_A(new.acs_amps(cal.zero.acs.mean))])
            for p in cal.points:
                _, _, b, a = cal.errors(p, new)
                rows.append([fmt_A(p.ref_A), f"{p.m.acs.mean:.4f} V", fmt_pct(b), fmt_pct(a)])
            self._set_table(["Reference", "ACS724 (at 5 V)", "Before", "After"], rows)
            self.fit.setText(f"zero {new.acs_zero_V:.4f} V · sensitivity "
                             f"{new.acs_sens_V_per_A * 1e3:.1f} mV/A (nominal 2.5000 V, 400.0 mV/A)")
        else:
            old = cal.old
            rows = []
            for ch in (3, 2, 1):
                rows.append([f"CH{ch} gain", f"{old.ina_gain[ch - 1]:.5f}",
                             f"{new.ina_gain[ch - 1]:.5f}"])
                rows.append([f"CH{ch} offset", fmt_A(old.ina_offset_A[ch - 1]),
                             fmt_A(new.ina_offset_A[ch - 1])])
            rows += [["ACS724 zero", f"{old.acs_zero_V:.4f} V", f"{new.acs_zero_V:.4f} V"],
                     ["ACS724 sensitivity", f"{old.acs_sens_V_per_A * 1e3:.1f} mV/A",
                      f"{new.acs_sens_V_per_A * 1e3:.1f} mV/A"],
                     ["DUT voltage gain", f"{old.vbus_gain:.4f}", f"{new.vbus_gain:.4f}"]]
            self._set_table(["Value", "Present", "New"], rows)
            problems = new.problems()
            worst = [abs(cal.errors(p, new)[1]) for p in cal.points]
            self.fit.setText("; ".join(problems) if problems else
                             (f"Worst INA3221 point after the fit: {max(worst) * 100:.3f}%"
                              if worst else "Nothing measured: saving keeps the present values."))
            self.next_btn.setEnabled(not problems)

    def _status(self, text: str, error: bool = False, ok: bool = False) -> None:
        color = theme.RED if error else (theme.GREEN if ok else theme.MUTED)
        self.status.setStyleSheet(f"color: {color};")
        self.status.setText(text)

    # ----------------------------------------------------------------- saving
    def _save(self) -> None:
        try:
            saved = self.cal.save()
        except (CommandError, TimeoutError, ValueError) as e:
            self._status(f"Not saved: {e}", error=True)
            return
        self._status(f"Saved to the device ({self.session.calibration_summary()}).", ok=True)
        self.saved.emit()
        self._refresh()
        self.steps.item(len(STEPS) - 1).setText(f"✓  {STEPS[-1].title}\n    saved")
        return saved

    def _reset_defaults(self) -> None:
        if QMessageBox.question(
                self, "Reset calibration",
                "Replace the device's calibration with the nominal values?") != QMessageBox.Yes:
            return
        s = self.session
        was = s.streaming
        try:
            if was:
                s.stop_stream()
            s.restore_default_calibration()
        except (CommandError, TimeoutError) as e:
            self._status(f"Error: {e}", error=True)
        finally:
            if was and not s.streaming:
                s.start_stream()
        self.cal.old = s.calibration.copy()
        self.saved.emit()
        self._status("The device now uses the nominal values.", ok=True)
        self._refresh()

    # -------------------------------------------------------------- closing
    def done(self, r: int) -> None:
        self._timer.stop()
        if self._measuring:
            self.session.stop_probe()
            self._measuring = None
        try:
            if self._used_sim_load:
                self.session.command("SIM:LOAD 0")
                self.session.command("SIM:WAVE ON")
            self.cal.end()
        except (CommandError, TimeoutError):
            pass
        super().done(r)
