"""Capture setup: mode, trigger, schedule, stop conditions and output
(record/capture.py does the work)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
    QWidget,
)

from ezpp.record.capture import MODES, PRESETS, CaptureConfig, preset

MODE_LABELS = {"continuous": "Continuous", "triggered": "Triggered", "interval": "Interval",
               "rundown": "Battery run-down"}
MODE_HINTS = {
    "continuous": "Stream and record everything until you press Stop.",
    "triggered": "Record a window around each event, like an oscilloscope.",
    "interval": "Short full-rate captures on a schedule, e.g. 10 s every 15 min.",
    "rundown": "1-second statistics until the battery reaches a cut-off voltage.",
}
START = {"continuous": "Start recording", "triggered": "Arm trigger", "interval": "Start schedule",
         "rundown": "Start run-down"}
SOURCES = [("", "None"), ("CURRENT", "Current (device)"), ("MARKER", "Marker input (device)"),
           ("EXT", "External input, pin 9 (device)"), ("UART", "UART rule"),
           ("DUT_ON", "DUT power switched on")]
CONDS = [("RISE", "rises above"), ("FALL", "falls below"), ("LONGER", "stays above for longer than"),
         ("SHORTER", "pulse shorter than")]


def _spin(lo: float, hi: float, decimals: int, suffix: str, step: float = 1.0) -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(decimals)
    s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setMinimumWidth(110)
    return s


def _section(title: str) -> QLabel:
    lab = QLabel(title)
    lab.setObjectName("cardTitle")
    return lab


class CaptureDialog(QDialog):
    def __init__(self, cfg: CaptureConfig, folder: str, dut: str, rule_names: list[str],
                 has_ina: bool = True, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Record")
        self.folder = folder
        self.rule_names = rule_names
        root = QVBoxLayout(self)
        root.setSpacing(8)

        top = QHBoxLayout()
        self.mode = QComboBox()
        for m in MODES:
            self.mode.addItem(MODE_LABELS[m], m)
        self.preset = QComboBox()
        self.preset.addItem("Preset…", "")
        for name in PRESETS:
            self.preset.addItem(name, name)
        top.addWidget(QLabel("Mode"))
        top.addWidget(self.mode)
        self.mode_hint = QLabel("")
        self.mode_hint.setObjectName("hint")
        top.addWidget(self.mode_hint, 1)
        top.addWidget(self.preset)
        root.addLayout(top)

        # Trigger
        self.trig_box = QFrame()
        self.trig_box.setObjectName("card")
        tg = QGridLayout(self.trig_box)
        tg.addWidget(_section("TRIGGER"), 0, 0, 1, 6)
        self.source = QComboBox()
        for key, label in SOURCES:
            self.source.addItem(label, key)
        self.cond = QComboBox()
        for key, label in CONDS:
            self.cond.addItem(label, key)
        self.level = _spin(-3000, 3000, 2, " mA")
        self.hyst = _spin(0, 1000, 2, " mA", 0.5)
        self.ptime = _spin(0.001, 60000, 3, " ms")
        self.marker = QComboBox()
        for i in range(4):
            self.marker.addItem(f"M{i}", i)
        self.rule = QComboBox()
        self.rule.addItems(rule_names)
        self.then_rule = QComboBox()
        self.then_rule.addItem("—", "")
        for r in rule_names:
            self.then_rule.addItem(r, r)
        self.then_ms = _spin(1, 60000, 0, " ms", 50)
        self.pre = _spin(0, 10000, 0, " ms", 50)
        self.post = _spin(0.01, 3600, 2, " s", 0.5)
        self.holdoff = _spin(0, 3600, 2, " s", 0.5)
        self.single = QCheckBox("Single (first match only)")
        tg.addWidget(QLabel("When"), 1, 0)
        tg.addWidget(self.source, 1, 1)
        tg.addWidget(self.marker, 1, 2)
        tg.addWidget(self.rule, 1, 2)
        tg.addWidget(self.cond, 1, 3)
        tg.addWidget(self.level, 1, 4)
        tg.addWidget(self.ptime, 1, 5)
        tg.addWidget(QLabel("hysteresis"), 2, 3, alignment=Qt.AlignRight)
        tg.addWidget(self.hyst, 2, 4)
        tg.addWidget(QLabel("And then"), 3, 0)
        tg.addWidget(self.then_rule, 3, 1)
        tg.addWidget(QLabel("matches within"), 3, 2, alignment=Qt.AlignRight)
        tg.addWidget(self.then_ms, 3, 3)
        tg.addWidget(QLabel("Pre-trigger"), 4, 0)
        tg.addWidget(self.pre, 4, 1)
        tg.addWidget(QLabel("Post-trigger"), 4, 2, alignment=Qt.AlignRight)
        tg.addWidget(self.post, 4, 3)
        tg.addWidget(QLabel("Hold-off"), 5, 0)
        tg.addWidget(self.holdoff, 5, 1)
        tg.addWidget(self.single, 5, 2, 1, 3)
        root.addWidget(self.trig_box)

        # Interval
        self.int_box = QFrame()
        self.int_box.setObjectName("card")
        ig = QHBoxLayout(self.int_box)
        self.length = _spin(0.1, 3600, 1, " s")
        self.every = _spin(1, 86400, 0, " s", 60)
        ig.addWidget(_section("SCHEDULE"))
        ig.addWidget(QLabel("Capture"))
        ig.addWidget(self.length)
        ig.addWidget(QLabel("every"))
        ig.addWidget(self.every)
        ig.addStretch(1)
        root.addWidget(self.int_box)

        # Stop conditions
        stop = QFrame()
        stop.setObjectName("card")
        sg = QGridLayout(stop)
        sg.addWidget(_section("STOP WHEN (FIRST ONE WINS; 0 = NOT USED)"), 0, 0, 1, 6)
        self.stop_h = _spin(0, 24 * 60, 2, " h", 0.5)
        self.stop_caps = QSpinBox()
        self.stop_caps.setRange(0, 1_000_000)
        self.stop_mah = _spin(0, 1e6, 2, " mAh", 10)
        self.stop_v = _spin(0, 30, 3, " V", 0.05)
        self.stop_rule = QComboBox()
        self.stop_rule.addItem("—", "")
        for r in rule_names:
            self.stop_rule.addItem(r, r)
        self.stop_gb = _spin(0, 10000, 1, " GB")
        for i, (label, w) in enumerate((("Duration", self.stop_h), ("Captures", self.stop_caps),
                                        ("Charge used", self.stop_mah), ("V_DUT below", self.stop_v),
                                        ("UART rule matches", self.stop_rule),
                                        ("Disk space below", self.stop_gb))):
            sg.addWidget(QLabel(label), 1 + i // 3, (i % 3) * 2)
            sg.addWidget(w, 1 + i // 3, (i % 3) * 2 + 1)
        if not has_ina:
            self.stop_v.setEnabled(False)
        root.addWidget(stop)

        # Output
        out = QFrame()
        out.setObjectName("card")
        form = QFormLayout(out)
        self.dut = QLineEdit(dut)
        self.dut.setPlaceholderText("e.g. RAK4631 node 3")
        self.notes = QLineEdit()
        self.notes.setPlaceholderText("firmware, settings, battery…")
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        self.folder_label = QLabel(folder)
        self.folder_label.setObjectName("hint")
        browse = QPushButton("Change…")
        browse.clicked.connect(self._browse)
        rl.addWidget(self.folder_label, 1)
        rl.addWidget(browse)
        form.addRow("DUT", self.dut)
        form.addRow("Notes", self.notes)
        form.addRow("Folder", row)
        root.addWidget(out)

        self.summary = QLabel("")
        self.summary.setWordWrap(True)
        self.summary.setObjectName("wizBody")
        root.addWidget(self.summary)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.start_btn = buttons.button(QDialogButtonBox.Ok)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.set_config(cfg)
        for w in (self.mode, self.source, self.cond, self.marker, self.rule, self.then_rule,
                  self.stop_rule):
            w.currentIndexChanged.connect(self._changed)
        for w in (self.level, self.hyst, self.ptime, self.then_ms, self.pre, self.post,
                  self.holdoff, self.length, self.every, self.stop_h, self.stop_mah, self.stop_v,
                  self.stop_gb, self.stop_caps):
            w.valueChanged.connect(self._changed)
        self.single.toggled.connect(self._changed)
        self.preset.currentIndexChanged.connect(self._load_preset)
        self._changed()
        self.resize(760, 640)

    # ------------------------------------------------------------- config
    def set_config(self, c: CaptureConfig) -> None:
        def pick(box: QComboBox, value) -> None:
            i = box.findData(value)
            if i >= 0:
                box.setCurrentIndex(i)
        pick(self.mode, c.mode)
        pick(self.source, c.source)
        pick(self.cond, c.cond)
        pick(self.marker, c.marker)
        if c.rule in self.rule_names:
            self.rule.setCurrentText(c.rule)
        pick(self.then_rule, c.then_rule if c.then_rule in self.rule_names else "")
        pick(self.stop_rule, c.stop_rule if c.stop_rule in self.rule_names else "")
        self.level.setValue(c.level_mA)
        self.hyst.setValue(c.hyst_mA)
        self.ptime.setValue(c.time_us / 1e3)
        self.then_ms.setValue(c.then_s * 1e3)
        self.pre.setValue(c.pre_s * 1e3)
        self.post.setValue(c.post_s)
        self.holdoff.setValue(c.holdoff_s)
        self.single.setChecked(c.single)
        self.length.setValue(c.length_s)
        self.every.setValue(c.every_s)
        self.stop_h.setValue(c.stop_after_s / 3600)
        self.stop_caps.setValue(c.stop_captures)
        self.stop_mah.setValue(c.stop_charge_mAh)
        self.stop_v.setValue(c.stop_vdut_V)
        self.stop_gb.setValue(c.stop_disk_GB)

    def config(self) -> CaptureConfig:
        return CaptureConfig(
            mode=self.mode.currentData(), source=self.source.currentData(),
            cond=self.cond.currentData(), level_mA=self.level.value(), hyst_mA=self.hyst.value(),
            time_us=int(round(self.ptime.value() * 1e3)), marker=self.marker.currentData(),
            rule=self.rule.currentText(), then_rule=self.then_rule.currentData(),
            then_s=self.then_ms.value() / 1e3, pre_s=self.pre.value() / 1e3,
            post_s=self.post.value(), holdoff_s=self.holdoff.value(),
            single=self.single.isChecked(), length_s=self.length.value(),
            every_s=self.every.value(), stop_after_s=self.stop_h.value() * 3600,
            stop_captures=self.stop_caps.value(), stop_charge_mAh=self.stop_mah.value(),
            stop_vdut_V=self.stop_v.value(), stop_rule=self.stop_rule.currentData(),
            stop_disk_GB=self.stop_gb.value())

    def _load_preset(self) -> None:
        name = self.preset.currentData()
        if name:
            self.set_config(preset(name))
            self._changed()

    def _changed(self) -> None:
        c = self.config()
        m = c.mode
        self.mode_hint.setText(MODE_HINTS[m])
        trig = m in ("triggered", "rundown")
        self.trig_box.setVisible(trig)
        self.int_box.setVisible(m == "interval")
        src = c.source
        device = src in ("CURRENT", "MARKER", "EXT")
        self.marker.setVisible(src == "MARKER")
        self.rule.setVisible(src == "UART")
        self.cond.setVisible(device)
        self.level.setVisible(src == "CURRENT")
        self.hyst.setVisible(src == "CURRENT")
        self.ptime.setVisible(device and c.cond in ("LONGER", "SHORTER"))
        for w in (self.pre, self.post, self.holdoff, self.single, self.then_rule, self.then_ms):
            w.setEnabled(bool(src))
        ok = not (m == "triggered" and not src) and not (src == "UART" and not c.rule)
        self.start_btn.setText(START[m])
        self.start_btn.setEnabled(ok)
        self.summary.setText(c.summary() if ok else "Choose what triggers a capture.")

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Folder for recordings", self.folder)
        if d:
            self.folder = d
            self.folder_label.setText(d)
