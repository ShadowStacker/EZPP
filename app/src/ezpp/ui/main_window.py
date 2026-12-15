"""Main window — milestones 1–8: connect, stream, view both current paths
fused into one trace, ranges, DUT power, the DUT's serial log with UART
rules, marker inputs, the LTC4150 charge cross-check, the calibration wizard,
recording to .h5 files in four capture modes (opened in a RecordingWindow),
and power states."""

from __future__ import annotations

import json
import time

import numpy as np
import os

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPushButton, QSplitter, QToolBar, QVBoxLayout, QWidget,
)

from ezpp import __version__
from ezpp.device.session import CommandError, DeviceSession
from ezpp.device.simulator import SimErrors, SimTransport
from ezpp.device.transport import DeviceInfo, SerialTransport, find_devices
from ezpp.core.uartlog import RuleSet
from ezpp.protocol import RANGE_NAMES

from . import theme
from ezpp.core import states as st_core
from ezpp.record.capture import CaptureConfig

from .cal_wizard import CalibrationWizard
from .capture_dialog import CaptureDialog
from .lane import EventLanes, RangeLane, StateLane
from .states_dialog import StatesDialog
from .logpane import BottomTabs
from .plot import CurrentPlot
from .rules_dialog import RulesDialog

RATES = [10_000, 50_000, 100_000, 200_000]
LIVE_SPAN = 1e9  # "everything in the live buffer"
WINDOWS = [1.0, 4.0, 10.0, 30.0]
SIM_ENTRY = DeviceInfo("Simulator (no hardware)", "sim")


def fmt_current(a: float | None) -> str:
    if a is None or not np.isfinite(a):
        return "—"
    x = abs(a)
    if x >= 1:
        return f"{a:.3f} A"
    if x >= 1e-3:
        return f"{a * 1e3:.2f} mA"
    return f"{a * 1e6:.1f} µA"


def fmt_power(w: float | None) -> str:
    if w is None or not np.isfinite(w):
        return "—"
    return f"{w * 1e3:.2f} mW" if abs(w) < 1 else f"{w:.3f} W"


def finite(v: np.ndarray) -> np.ndarray:
    return v[np.isfinite(v)]


class StatCard(QFrame):
    def __init__(self, title: str, color: str = theme.TEXT) -> None:
        super().__init__()
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(2)
        t = QLabel(title.upper())
        t.setObjectName("cardTitle")
        self.value = QLabel("—")
        self.value.setObjectName("cardValue")
        self.value.setStyleSheet(f"color: {color};")
        self.source = QLabel("")
        self.source.setObjectName("cardSource")
        lay.addWidget(t)
        lay.addWidget(self.value)
        lay.addWidget(self.source)

    def set(self, text: str, source: str = "") -> None:
        self.value.setText(text)
        self.source.setText(source)


def fmt_mAh(coulombs: float | None) -> str:
    if coulombs is None or not np.isfinite(coulombs):
        return "—"
    mah = coulombs / 3.6
    return f"{mah:.4f} mAh" if abs(mah) < 10 else f"{mah:.2f} mAh"


class ChargeCard(QFrame):
    """Charge since the stream started, from all three sensors: the INA3221
    (the reference), the ACS724 and the LTC4150, which counts on its own."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(4)
        t = QLabel("CHARGE CROSS-CHECK")
        t.setObjectName("cardTitle")
        lay.addWidget(t)
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        self.cells: list[tuple[QLabel, QLabel, QLabel]] = []
        for row, name in enumerate(("INA3221 ∫", "ACS724 ∫", "LTC4150")):
            labels = (QLabel(name), QLabel("—"), QLabel(""))
            for col, lab in enumerate(labels):
                lab.setObjectName("chargeCell")
                grid.addWidget(lab, row, col, alignment=Qt.AlignRight if col else Qt.AlignLeft)
            self.cells.append(labels)
        lay.addLayout(grid)
        self.note = QLabel("")
        self.note.setObjectName("cardSource")
        lay.addWidget(self.note)

    def update_from(self, s: DeviceSession) -> None:
        ina = s.ina_charge_C if s.ina_present else None
        acs = s.acs_charge_over_ina_span() if ina is not None else s.acs_charge_C
        ref = ina if ina is not None else acs
        self.cells[0][1].setText(fmt_mAh(ina))
        self.cells[0][2].setText("ref" if ina is not None else "")
        self.cells[1][1].setText(fmt_mAh(acs))
        if ina is not None and abs(ina) > 1e-6:
            d = (acs - ina) / ina * 100
            self.cells[1][2].setText(f"{d:+.1f}%")
            self.cells[1][2].setStyleSheet(f"color: {theme.GREEN if abs(d) < 3 else theme.AMBER};")
        else:
            self.cells[1][2].setText("ref" if ina is None else "")
            self.cells[1][2].setStyleSheet("")
        per = s.ltc_C_per_tick
        if per is None:
            self.cells[2][1].setText("—")
            self.cells[2][2].setText("")
            self.note.setText("")
            return
        n = s.ltc_net
        self.cells[2][1].setText(f"{n} tick{'s' if n != 1 else ''}")
        expected = ref / per if ref is not None else 0.0
        if n == 0 and expected < 1:
            self.cells[2][2].setText("waiting")
            self.cells[2][2].setStyleSheet(f"color: {theme.MUTED};")
        else:
            ok = abs(n - expected) <= 1.05   # a tick is the resolution
            self.cells[2][2].setText("ok" if ok else f"expected {expected:.1f}")
            self.cells[2][2].setStyleSheet(f"color: {theme.GREEN if ok else theme.AMBER};")
        nxt = (np.floor(max(ref or 0.0, 0.0) / per) + 1) * per
        self.note.setText(f"{per / 3.6:.4f} mAh per LTC4150 tick · next at {fmt_mAh(nxt)}")


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None) -> None:
        super().__init__()
        self.setWindowTitle(f"EZPP {__version__}")
        self.resize(1280, 900)
        self.settings = settings or QSettings("EZPP", "EZPP")
        self.session: DeviceSession | None = None
        self._devices: list[DeviceInfo] = []
        self._log_seen = 0
        self._view_end: float | None = None   # None: follow the live data
        self._cursor: float | None = None
        self._build()
        self.refresh_devices()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)  # ~30 fps

    # -------------------------------------------------------------- layout
    def _build(self) -> None:
        tb = QToolBar("Main")
        tb.setMovable(False)
        self.addToolBar(tb)

        self.device_box = QComboBox()
        self.device_box.setMinimumWidth(260)
        self.refresh_btn = QPushButton("↻")
        self.refresh_btn.setToolTip("Look for devices again")
        self.connect_btn = QPushButton("Connect")
        self.stream_btn = QPushButton("Start")
        self.stream_btn.setObjectName("primary")
        self.rate_box = QComboBox()
        for r in RATES:
            self.rate_box.addItem(f"{r // 1000} kSPS", r)
        self.rate_box.setCurrentIndex(RATES.index(100_000))
        self.devsim_chk = QCheckBox("Test signal")
        self.devsim_chk.setToolTip("Firmware generates a synthetic waveform (SIM ON): tests USB and the app without sensors")
        self.zero_btn = QPushButton("Zero")
        self.zero_btn.setToolTip(
            "Remove the ACS724's offset: lines it up with the INA3221 if present,\n"
            "otherwise treats the last second as 0 A (DUT off).")
        self.range_box = QComboBox()
        self.range_box.setMinimumWidth(150)
        self.range_box.addItem("Range AUTO", "AUTO")
        for name in RANGE_NAMES:
            self.range_box.addItem(f"Range {name}", name)
        self.range_box.setToolTip(
            "AUTO: switches by itself while streaming (needs the INA3221)\n"
            "LOW: 10 Ω shunt, best below ~6 mA\nMID: 1 Ω shunt, up to ~100 mA\n"
            "HIGH: 0.1 Ω shunt, up to ~1 A, lowest voltage drop")
        self.dut_btn = QPushButton("DUT on")
        self.dut_btn.setObjectName("dutOn")
        self.dut_btn.setToolTip("Power switch for the device under test")
        self.cycle_btn = QPushButton("Power cycle")
        self.cycle_btn.setToolTip("Switch the DUT off for 1 s, then on again")
        self.window_box = QComboBox()
        for w in WINDOWS:
            self.window_box.addItem(f"Window {w:g} s", w)
        self.window_box.setCurrentIndex(1)
        self.live_btn = QPushButton("● Live")
        self.live_btn.setObjectName("live")
        self.live_btn.setToolTip("Back to the live view (after picking a line in the log)")

        for w in (self.device_box, self.refresh_btn, self.connect_btn):
            tb.addWidget(w)
        tb.addSeparator()
        self.rec_btn = QPushButton("● Rec")
        self.rec_btn.setObjectName("rec")
        self.rec_btn.setToolTip("Record everything to an .h5 file (starts the stream if needed)")
        for w in (self.stream_btn, self.rec_btn, self.rate_box, self.devsim_chk, self.zero_btn):
            tb.addWidget(w)
        tb.addSeparator()
        tb.addWidget(self.range_box)
        tb.addSeparator()
        tb.addWidget(self.dut_btn)
        tb.addWidget(self.cycle_btn)

        mb = self.menuBar()
        file_menu = mb.addMenu("&File")
        self.open_action = file_menu.addAction("&Open recording…")
        self.open_action.setShortcut("Ctrl+O")
        self.rec_action = file_menu.addAction("&Record…")
        self.rec_action.setShortcut("Ctrl+R")
        self.compare_action = file_menu.addAction("&Compare recordings…")
        file_menu.addSeparator()
        file_menu.addAction("&Quit", self.close).setShortcut("Ctrl+Q")
        dev_menu = mb.addMenu("&Device")
        self.cal_action = dev_menu.addAction("&Calibrate…")
        self.cal_action.setToolTip("Calibration wizard: zero offsets and gains against a "
                                   "multimeter, saved in the device's EEPROM")
        self.rules_action = dev_menu.addAction("UART &rules and markers…")
        an_menu = mb.addMenu("&Analysis")
        self.states_action = an_menu.addAction("Power &states…")


        self.refresh_btn.clicked.connect(self.refresh_devices)
        self.connect_btn.clicked.connect(self.toggle_connect)
        self.stream_btn.clicked.connect(self.toggle_stream)
        self.rate_box.currentIndexChanged.connect(self._rate_changed)
        self.devsim_chk.toggled.connect(self._devsim_changed)
        self.zero_btn.clicked.connect(self._zero)
        self.cal_action.triggered.connect(self.open_calibration)
        self.rec_btn.clicked.connect(self.toggle_recording)
        self.rec_action.triggered.connect(self.toggle_recording)
        self.open_action.triggered.connect(self.open_recording_dialog)
        self.compare_action.triggered.connect(lambda: self.open_compare())
        self.rules_action.triggered.connect(self.edit_rules)
        self.states_action.triggered.connect(self.edit_states)
        self.range_box.currentIndexChanged.connect(self._range_changed)
        self.dut_btn.clicked.connect(self._toggle_dut)
        self.cycle_btn.clicked.connect(self._power_cycle)
        self.live_btn.clicked.connect(self.go_live)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        plot_frame = QFrame()
        plot_frame.setObjectName("card")
        pl = QVBoxLayout(plot_frame)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 0, 4)
        self.view_label = QLabel("LIVE")
        self.view_label.setObjectName("cardTitle")
        head.addWidget(self.view_label)
        head.addStretch(1)
        head.addWidget(self.live_btn)
        head.addWidget(self.window_box)
        self.live_btn.setVisible(False)
        pl.addLayout(head)
        self.plot = CurrentPlot()
        self.lane = RangeLane()
        self.lanes = EventLanes()
        self.state_lane = StateLane()
        pl.addWidget(self.plot)
        pl.addWidget(self.lane)
        pl.addWidget(self.state_lane)
        pl.addWidget(self.lanes)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_now = StatCard("Now (100 ms)", theme.AMBER)
        self.card_avg = StatCard("Average")
        self.card_peak = StatCard("Peak")
        self.card_min = StatCard("Minimum")
        self.card_volt = StatCard("DUT voltage", theme.BLUE)
        self.card_power = StatCard("Average power")
        self.card_charge = ChargeCard()
        for c in (self.card_now, self.card_avg, self.card_peak, self.card_min, self.card_volt,
                  self.card_power):
            cards.addWidget(c, 2)
        cards.addWidget(self.card_charge, 3)

        top = QWidget()
        top_lay = QVBoxLayout(top)
        top_lay.setContentsMargins(0, 0, 0, 0)
        top_lay.setSpacing(12)
        top_lay.addWidget(plot_frame, 1)
        top_lay.addLayout(cards)
        self.tabs = BottomTabs()
        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([620, 220])
        root.addWidget(split, 1)
        self.setCentralWidget(central)

        u = self.tabs.uart
        u.capture_changed.connect(self._capture_changed)
        u.baud_changed.connect(self._baud_changed)
        u.rules_requested.connect(self.edit_rules)
        u.jump.connect(self.jump_to)
        self.tabs.events.jump.connect(self.jump_to)
        self.tabs.states.edit_requested.connect(self.edit_states)

        sb = self.statusBar()
        self.st_conn = QLabel("Not connected")
        self.st_rate = QLabel("")
        self.st_pkts = QLabel("")
        self.st_errs = QLabel("")
        self.st_dev = QLabel("")
        self.st_ina = QLabel("")
        self.st_cal = QLabel("")
        for w in (self.st_conn, self.st_cal, self.st_rate, self.st_pkts, self.st_errs, self.st_ina,
                  self.st_dev):
            sb.addWidget(w)
        self._sync_controls()

    # ------------------------------------------------------------- actions
    def refresh_devices(self) -> None:
        self._devices = [*find_devices(), SIM_ENTRY]
        self.device_box.clear()
        for d in self._devices:
            self.device_box.addItem(d.name)

    def toggle_connect(self) -> None:
        if self.session:
            self.disconnect_device()
        else:
            self.connect_device(self._devices[self.device_box.currentIndex()])

    def connect_device(self, info: DeviceInfo) -> bool:
        try:
            transport = (SimTransport(errors=SimErrors.typical()) if info.kind == "sim"
                         else SerialTransport(info.cmd_port, info.data_port))
            session = DeviceSession(transport)
            session.connect()
        except Exception as e:
            QMessageBox.critical(self, "Could not connect", str(e))
            return False
        self.session = session
        self._apply_saved(session)
        self.tabs.uart.reset()
        self.tabs.events.reset()
        self.go_live()
        self._show_range(session)
        rate = session.rate_hz
        if rate in RATES:
            self.rate_box.blockSignals(True)
            self.rate_box.setCurrentIndex(RATES.index(rate))
            self.rate_box.blockSignals(False)
        self._sync_controls()
        return True

    def disconnect_device(self) -> None:
        if self.session:
            self.session.close()
            self._log_seen = 0
            self.session = None
        self._sync_controls()

    def toggle_stream(self) -> None:
        if not self.session:
            return
        try:
            if self.session.streaming:
                self.session.stop_stream()
            else:
                self.session.start_stream()
        except (CommandError, TimeoutError) as e:
            self._append_log(f"Error: {e}")
        self._sync_controls()

    def _rate_changed(self) -> None:
        if self.session and not self.session.streaming:
            try:
                self.session.set_rate(self.rate_box.currentData())
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")

    def _devsim_changed(self, on: bool) -> None:
        if self.session and not self.session.streaming:
            try:
                self.session.set_device_sim(on)
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")

    def _range_changed(self) -> None:
        s = self.session
        if not s:
            return
        try:
            s.set_range(self.range_box.currentData())
        except (CommandError, TimeoutError) as e:
            self._append_log(f"Error: {e}")
        self._show_range(s)

    def _show_range(self, s: DeviceSession | None) -> None:
        """Select the session's mode in the box; in AUTO, show the range in use."""
        if not s:
            return
        want = "AUTO" if s.range_auto else s.range
        idx = self.range_box.findData(want)
        auto_text = f"Range AUTO · {s.range}" if s.range_auto and s.range else "Range AUTO"
        self.range_box.blockSignals(True)
        if idx >= 0 and self.range_box.currentIndex() != idx:
            self.range_box.setCurrentIndex(idx)
        if self.range_box.itemText(0) != auto_text:
            self.range_box.setItemText(0, auto_text)
        self.range_box.blockSignals(False)

    # ---------------------------------------- serial log, rules and markers
    def _apply_saved(self, s: DeviceSession) -> None:
        """Rules, marker names and the capture settings from last time."""
        st = self.settings
        rules = st.value("uart/rules")
        if rules:
            try:
                s.set_rules(RuleSet.from_json(str(rules)))
            except (ValueError, TypeError):
                pass
        names = st.value("markers/names")
        if names:
            try:
                loaded = json.loads(str(names))
                s.marker_names = [str(x) for x in loaded][:4] + s.marker_names[len(loaded):]
            except ValueError:
                pass
        try:
            mask = st.value("markers/mask")
            if mask is not None and int(mask) != s.marker_mask:
                s.set_markers(int(mask))
            baud = st.value("uart/baud")
            on = st.value("uart/on")
            if s.uart_on is not None and (baud is not None or on is not None):
                s.set_uart(None if on is None else str(on).lower() in ("true", "1"),
                           None if baud is None else int(baud))
        except (CommandError, TimeoutError, ValueError) as e:
            self._append_log(f"Could not restore the serial-log / marker settings: {e}")
        self.tabs.uart.show_device(s.uart_on, s.uart_baud)

    def _capture_changed(self, on: bool) -> None:
        if self.session:
            try:
                self.session.set_uart(on=on)
                self.settings.setValue("uart/on", on)
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")
            self.tabs.uart.show_device(self.session.uart_on, self.session.uart_baud)

    def _baud_changed(self, baud: int) -> None:
        if self.session:
            try:
                self.session.set_uart(baud=baud)
                self.settings.setValue("uart/baud", baud)
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")
            self.tabs.uart.show_device(self.session.uart_on, self.session.uart_baud)

    def edit_rules(self) -> RulesDialog:
        s = self.session
        rules = s.rules if s else RuleSet.from_json(str(self.settings.value("uart/rules") or "[]"))
        mask = s.marker_mask if s else 0
        names = s.marker_names if s else [f"M{i}" for i in range(4)]
        dlg = RulesDialog(rules, mask, names, self)
        dlg.accepted.connect(lambda: self._rules_saved(dlg))
        dlg.open()
        return dlg

    def _rules_saved(self, dlg: RulesDialog) -> None:
        new = dlg.rules()
        s = self.session
        if s:
            old = {(r.name, r.pattern): r.matches for r in s.rules.rules}
            for r in new.rules:
                r.matches = old.get((r.name, r.pattern), 0)
            s.set_rules(new)
            s.marker_names = dlg.marker_names()
            if dlg.marker_mask() != s.marker_mask:
                try:
                    s.set_markers(dlg.marker_mask())
                except (CommandError, TimeoutError) as e:
                    self._append_log(f"Error: {e}")
        self.settings.setValue("uart/rules", new.to_json())
        self.settings.setValue("markers/names", json.dumps(dlg.marker_names()))
        self.settings.setValue("markers/mask", dlg.marker_mask())

    # -------------------------------------------------------------- recording
    def recordings_dir(self) -> str:
        default = os.path.join(
            QStandardPaths.writableLocation(QStandardPaths.DocumentsLocation) or os.path.expanduser("~"),
            "EZPP")
        return str(self.settings.value("recording/dir") or default)

    def toggle_recording(self) -> None:
        s = self.session
        if not s:
            return
        if s.recorder:
            s.stop_recording()
            self._sync_controls()
            return
        dlg = CaptureDialog(self.saved_capture(), self.recordings_dir(),
                            str(self.settings.value("recording/dut") or ""),
                            [r.name for r in s.rules.rules], s.ina_present, self)
        if dlg.exec() != QDialog.Accepted:
            return
        cfg = dlg.config()
        self.settings.setValue("capture/config", json.dumps(cfg.to_dict()))
        self.start_recording(dlg.folder, dlg.dut.text().strip(), dlg.notes.text().strip(), cfg)

    def saved_capture(self) -> CaptureConfig:
        try:
            return CaptureConfig.from_dict(json.loads(str(self.settings.value("capture/config"))))
        except (TypeError, ValueError):
            return CaptureConfig()

    def start_recording(self, folder: str, dut: str = "", notes: str = "",
                        capture: CaptureConfig | None = None) -> str | None:
        s = self.session
        if not s:
            return None
        self.settings.setValue("recording/dir", folder)
        self.settings.setValue("recording/dut", dut)
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in dut)[:40]
        name = time.strftime("%Y-%m-%d_%H%M%S") + (f"_{safe}" if safe else "") + ".h5"
        path = os.path.join(folder, name)
        try:
            s.start_recording(path, dut, notes, {"window_s": self.window_box.currentData(),
                                                 "states": json.loads(st_core.states_to_json(
                                                     self.state_defs))}, capture)
        except (OSError, RuntimeError, CommandError, TimeoutError) as e:
            QMessageBox.critical(self, "Could not record", str(e))
            return None
        self._last_recording = path
        self._sync_controls()
        return path

    def open_recording_dialog(self) -> None:
        start = getattr(self, "_last_recording", None) or self.recordings_dir()
        path, _ = QFileDialog.getOpenFileName(self, "Open a recording", start,
                                              "EZPP recordings (*.h5);;All files (*)")
        if path:
            self.open_recording(path)

    def open_recording(self, path: str):
        from ezpp.record.reader import NotARecording

        from .viewer import RecordingWindow
        rules = self.session.rules if self.session else None
        try:
            w = RecordingWindow(path, rules, state_defs=self.state_defs)
        except (NotARecording, OSError, KeyError) as e:
            QMessageBox.critical(self, "Could not open the recording", str(e))
            return None
        self._viewers = [v for v in getattr(self, "_viewers", []) if v.isVisible()] + [w]
        w.show()
        return w

    def open_compare(self, files: list[str] | None = None):
        from .compare_window import CompareWindow
        rules = self.session.rules if self.session else None
        w = CompareWindow(self.recordings_dir(), rules, self.state_defs, files)
        self._viewers = [v for v in getattr(self, "_viewers", []) if v.isVisible()] + [w]
        w.show()
        return w

    def _show_recording(self, s: DeviceSession | None) -> None:
        rec = s.recorder if s else None
        if rec is None:
            text, name = "● Rec", "rec"
        else:
            i = rec.info
            cap = s.capture
            tag = {"triggered": "TRIG", "interval": "INT", "rundown": "RUN"}.get(
                cap.cfg.mode if cap else "", "")
            n = f" {cap.state.captures}" if tag and tag != "RUN" else ""
            text = (f"■ {tag + n + ' · ' if tag else ''}{int(i.seconds) // 60}:"
                    f"{int(i.seconds) % 60:02d} · {i.bytes / 1e6:.1f} MB")
            name = "recording"
            if rec.error:
                self._append_log(f"Recording error: {rec.error}")
                s.stop_recording()
                text, name = "● Rec", "rec"
        if self.rec_btn.text() != text:
            self.rec_btn.setText(text)
        if self.rec_btn.objectName() != name:
            self.rec_btn.setObjectName(name)
            self.rec_btn.style().unpolish(self.rec_btn)
            self.rec_btn.style().polish(self.rec_btn)

    # ---------------------------------------------------------- power states
    @property
    def state_defs(self) -> list:
        if not hasattr(self, "_state_defs"):
            try:
                self._state_defs = st_core.states_from_json(str(self.settings.value("states/defs")))
            except (TypeError, ValueError, KeyError):
                self._state_defs = list(st_core.DEFAULT_STATES)
        return self._state_defs

    def edit_states(self) -> StatesDialog:
        s = self.session
        rules = [r.name for r in s.rules.rules] if s else []
        names = s.marker_names if s else [f"M{i}" for i in range(4)]
        dlg = StatesDialog(self.state_defs, rules, names, self)
        dlg.accepted.connect(lambda: self._states_saved(dlg))
        dlg.open()
        return dlg

    def _states_saved(self, dlg: StatesDialog) -> None:
        self._state_defs = dlg.states()
        self.settings.setValue("states/defs", st_core.states_to_json(self._state_defs))
        self._states_at = 0.0

    def _update_states(self, s: DeviceSession, t0: float, t1: float, end) -> None:
        """Classify the span on screen, twice a second (1 ms bins of the fused trace)."""
        now = time.monotonic()
        if now - getattr(self, "_states_at", 0.0) < 0.5:
            return
        self._states_at = now
        span = t1 - t0
        bins = int(min(max(span / 1e-3, 200), 30_000))
        w = s.fused_buffer.window(span, bins, end)
        defs = self.state_defs
        if w is None or not len(w.t):
            self.state_lane.update_states([], defs, t0, t1)
            return
        dt = span / bins
        state = st_core.classify(w.t, w.vmean, dt, defs, s.marker_history, list(s.rule_hits))
        self.state_lane.update_states(st_core.segments(w.t, state, dt), defs, t0, t1)
        self.tabs.states.show_rows(st_core.summarize(w.vmean, state, dt, defs), span)

    def _capture_spans(self, s: DeviceSession) -> list[tuple[float, float]]:
        cap = s.capture
        if cap is None or s._t_origin_ns is None:
            return []
        o = s._t_origin_ns
        return [((a - o) * 1e-9, (b - o) * 1e-9) for a, b, _, _ in cap.state.windows[-60:]]

    # ------------------------------------------------------------ calibration
    def open_calibration(self) -> CalibrationWizard | None:
        if not self.session:
            return None
        dlg = CalibrationWizard(self.session, self)
        dlg.saved.connect(self._show_cal)
        dlg.finished.connect(lambda _: (self._show_cal(), self._sync_controls()))
        dlg.open()
        return dlg

    def _show_cal(self) -> None:
        s = self.session
        if not s:
            self.st_cal.setText("")
            return
        c = s.calibration
        if c.source == "eeprom" and c.date:
            text = f"cal {time.strftime('%Y-%m-%d', time.localtime(c.date))}"
            color = theme.MUTED
        elif c.source == "unsaved":
            text, color = "cal unsaved", theme.AMBER
        else:
            text, color = "uncalibrated", theme.AMBER
        self.st_cal.setText(text)
        self.st_cal.setToolTip(f"Calibration: {s.calibration_summary()}")
        self.st_cal.setStyleSheet(f"color: {color};")

    # ------------------------------------------------------- time navigation
    def jump_to(self, t: float) -> None:
        """Show time t (seconds since stream start) in the middle of the plot."""
        seconds = float(self.window_box.currentData())
        self._view_end = t + seconds / 2
        self._cursor = t
        self.live_btn.setVisible(True)
        self.view_label.setText(f"AT {t:.3f} s")
        s = self.session
        if s and len(s.buffer):
            t_old = s.buffer.latest(LIVE_SPAN)[0]
            if len(t_old) and t < t_old[0]:
                self._append_log(f"{t:.3f} s is older than the live buffer keeps "
                                 "(record with ● Rec to keep everything)")

    def go_live(self) -> None:
        self._view_end = None
        self._cursor = None
        self.live_btn.setVisible(False)
        self.view_label.setText("LIVE")
        self.tabs.uart.follow.setChecked(True)
        self.tabs.events.follow.setChecked(True)

    def _toggle_dut(self) -> None:
        s = self.session
        if s and s.dut_on is not None:
            try:
                s.set_dut_power(not s.dut_on)
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")
            self._show_dut(s)

    def _power_cycle(self) -> None:
        if self.session:
            try:
                self.session.power_cycle(1000)
            except (CommandError, TimeoutError) as e:
                self._append_log(f"Error: {e}")
            self._show_dut(self.session)

    def _show_dut(self, s: DeviceSession | None) -> None:
        on = bool(s and s.dut_on)
        fault = s.dut_fault_mA if s else None
        if fault is not None and not on:
            text, name = "DUT off · fault", "dutFault"
        else:
            text, name = ("DUT on", "dutOn") if on else ("DUT off", "dutOff")
        if self.dut_btn.text() != text:
            self.dut_btn.setText(text)
            self.dut_btn.setObjectName(name)
            self.dut_btn.style().unpolish(self.dut_btn)
            self.dut_btn.style().polish(self.dut_btn)

    def _zero(self) -> None:
        if self.session:
            try:
                self.session.zero()
            except RuntimeError as e:
                self._append_log(str(e))

    def _sync_controls(self) -> None:
        s = self.session
        connected = s is not None
        streaming = bool(s and s.streaming)
        self.device_box.setEnabled(not connected)
        self.refresh_btn.setEnabled(not connected)
        self.connect_btn.setText("Disconnect" if connected else "Connect")
        self.stream_btn.setEnabled(connected)
        self.stream_btn.setText("Stop" if streaming else "Start")
        self.rate_box.setEnabled(connected and not streaming)
        is_sim_device = bool(s and s.descriptor.get("board") == "simulator")
        self.devsim_chk.setEnabled(connected and not streaming and not is_sim_device)
        self.zero_btn.setEnabled(streaming)
        self.cal_action.setEnabled(connected and not (s and s.recorder))
        self.rec_btn.setEnabled(connected)
        self.rec_action.setEnabled(connected)
        self.rec_action.setText("Stop &recording" if s and s.recorder else "&Record…")
        self.rate_box.setEnabled(connected and not streaming)
        self._show_recording(s)
        self._show_cal()
        self.range_box.setEnabled(bool(s and s.range))
        has_dut = bool(s and s.dut_on is not None)
        self.dut_btn.setEnabled(has_dut)
        self.cycle_btn.setEnabled(has_dut)
        self._show_dut(s)
        if s:
            parts = (s.idn.split(",") + ["", "", "", ""])[:4]
            self.st_conn.setText(f"● {parts[1]} {parts[2]} · fw {parts[3]}")
        else:
            self.st_conn.setText("Not connected")
        self.st_conn.setStyleSheet(f"color: {theme.GREEN if s else theme.MUTED};")

    def _append_log(self, text: str) -> None:
        self.tabs.append_app_log(text)

    # ---------------------------------------------------------------- tick
    def _tick(self) -> None:
        s = self.session
        if not s:
            return
        entries = list(s.log)
        for e in entries[self._log_seen:]:
            self.tabs.append_app_log(e.text, e.wall_time)
        self._log_seen = len(entries)
        if s.log.maxlen and len(entries) >= s.log.maxlen:
            s.log.clear()
            self._log_seen = 0

        seconds = float(self.window_box.currentData())
        bins = max(200, self.plot.width())
        end = self._view_end
        w = s.fused_buffer.window(seconds, bins, end)
        self.plot.update_window(w, seconds)
        self.plot.update_ina(s.ina_buffer.window(seconds, bins, end) if len(s.ina_buffer) else None)
        self.plot.set_acs_raw(s.buffer.window(seconds, bins, end) if self.plot.show_acs_raw else None)
        t1 = end if end is not None else (w.t_end if w is not None else None)
        if t1 is not None:
            t0 = t1 - seconds
            self.plot.set_view(t0, t1)
            self.lane.update_lane(s, t0, t1)
            self.lanes.update_lanes(s, t0, t1)
            self.plot.update_rule_lines([(t, r) for t, r, _ in list(s.rule_hits) if t0 <= t <= t1])
            self.plot.set_captures(self._capture_spans(s))
            self._update_states(s, t0, t1, end)
        else:
            self.lane.clear_lane()
            self.lanes.clear_lanes()
            self.plot.update_rule_lines([])
        self.plot.set_cursor(self._cursor)
        self.tabs.uart.pull(s.uart)
        self.tabs.events.pull(s.events)
        self.card_charge.update_from(s)
        self._show_range(s)
        self._show_dut(s)
        self._update_cards(s, seconds)

        d = s.decoder.stats
        supply = f" · {s.supply_V:.2f} V" if s.supply_V else ""
        self.st_rate.setText(f"ACS {s.rate_hz / 1000:g} kSPS{supply} · {s.data_rate_Bps() / 1e3:.0f} kB/s")
        if s.ina_present:
            missed = s.status.ina_missed if s.status else 0
            self.st_ina.setText(
                f"INA {1 / s.ina.cycle_s:.0f}/s · missed {missed} · unusable {s.ina_invalid}")
            self.st_ina.setStyleSheet(f"color: {theme.RED if missed else theme.MUTED};")
        else:
            self.st_ina.setText("INA3221 not found" if s.descriptor else "")
        self.st_pkts.setText(f"{d.packets:,} packets")
        lost = d.lost_packets
        ev_lost = s.marker_lost + (s.status.events_lost if s.status else 0)
        ev = f" · events lost {ev_lost}" if ev_lost else ""
        self.st_errs.setText(f"lost {lost} · CRC {d.crc_errors} · gaps {s.buffer.gaps}{ev}")
        self.st_errs.setStyleSheet(
            f"color: {theme.RED if (lost or d.crc_errors or ev_lost) else theme.MUTED};")
        if s.status:
            st = s.status
            self.st_dev.setText(
                f"device drop {st.packets_dropped} · ovr {st.overruns} · "
                f"buf {st.buf_fill_permille / 10:.0f}% · {st.temp_c:.0f} °C")
        self._show_recording(s)
        if s.streaming != (self.stream_btn.text() == "Stop"):
            self._sync_controls()

    def _update_cards(self, s: DeviceSession, seconds: float) -> None:
        """Fast extremes come from the ACS724; levels and averages from the
        INA3221 when it is there, because it is far more accurate."""
        _, acs_now = s.buffer.latest(0.1)
        _, acs_win = s.fused_buffer.latest(seconds)
        acs_now, acs_win = finite(acs_now), finite(acs_win)
        _, ina_now = s.ina_buffer.latest(0.1)
        _, ina_win = s.ina_buffer.latest(seconds)
        ina_now, ina_win = finite(ina_now), finite(ina_win)
        _, v_now = s.vdut_buffer.latest(0.1)
        _, v_win = s.vdut_buffer.latest(seconds)
        v_now, v_win = finite(v_now), finite(v_win)

        def level(ina: np.ndarray, acs: np.ndarray, f) -> tuple[str, str]:
            if len(ina):
                return fmt_current(float(f(ina))), "INA3221"
            if len(acs):
                return fmt_current(float(f(acs))), "ACS724"
            return "—", ""

        self.card_now.set(*level(ina_now, acs_now, np.mean))
        self.card_avg.set(*level(ina_win, acs_win, np.mean))
        self.card_min.set(*level(ina_win, acs_win, np.min))
        self.card_peak.set(fmt_current(float(acs_win.max())) if len(acs_win) else "—",
                           "fused" if len(acs_win) else "")
        self.card_volt.set(f"{float(v_now.mean()):.3f} V" if len(v_now) else "—",
                           "INA3221 CH3 bus" if len(v_now) else "")
        if len(ina_win) and len(v_win):
            self.card_power.set(fmt_power(float(ina_win.mean() * v_win.mean())), "INA3221")
        else:
            self.card_power.set("—")

    def closeEvent(self, event) -> None:
        self.disconnect_device()
        super().closeEvent(event)
