"""Main window — milestones 1–4: connect, stream, view both current paths, ranges, DUT power."""

from __future__ import annotations

import time

import numpy as np
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
    QPlainTextEdit, QPushButton, QSizePolicy, QToolBar, QVBoxLayout, QWidget,
)

from ezpp import __version__
from ezpp.device.session import CommandError, DeviceSession
from ezpp.device.simulator import SimTransport
from ezpp.device.transport import DeviceInfo, SerialTransport, find_devices
from ezpp.protocol import RANGE_NAMES

from . import theme
from .lane import RangeLane
from .plot import CurrentPlot

RATES = [10_000, 50_000, 100_000, 200_000]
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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"EZPP {__version__}")
        self.resize(1280, 820)
        self.session: DeviceSession | None = None
        self._devices: list[DeviceInfo] = []
        self._log_seen = 0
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
        self.refresh_btn = QPushButton("Refresh")
        self.connect_btn = QPushButton("Connect")
        self.stream_btn = QPushButton("Start")
        self.stream_btn.setObjectName("primary")
        self.rate_box = QComboBox()
        for r in RATES:
            self.rate_box.addItem(f"{r // 1000} kSPS", r)
        self.rate_box.setCurrentIndex(RATES.index(100_000))
        self.devsim_chk = QCheckBox("On-device test signal")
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

        for w in (self.device_box, self.refresh_btn, self.connect_btn):
            tb.addWidget(w)
        tb.addSeparator()
        for w in (self.stream_btn, self.rate_box, self.devsim_chk, self.zero_btn):
            tb.addWidget(w)
        tb.addSeparator()
        tb.addWidget(self.range_box)
        tb.addSeparator()
        tb.addWidget(self.dut_btn)
        tb.addWidget(self.cycle_btn)
        spacer = QWidget()
        spacer.setObjectName("spacer")
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)
        tb.addWidget(self.window_box)

        self.refresh_btn.clicked.connect(self.refresh_devices)
        self.connect_btn.clicked.connect(self.toggle_connect)
        self.stream_btn.clicked.connect(self.toggle_stream)
        self.rate_box.currentIndexChanged.connect(self._rate_changed)
        self.devsim_chk.toggled.connect(self._devsim_changed)
        self.zero_btn.clicked.connect(self._zero)
        self.range_box.currentIndexChanged.connect(self._range_changed)
        self.dut_btn.clicked.connect(self._toggle_dut)
        self.cycle_btn.clicked.connect(self._power_cycle)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        plot_frame = QFrame()
        plot_frame.setObjectName("card")
        pl = QVBoxLayout(plot_frame)
        pl.setContentsMargins(8, 8, 8, 8)
        pl.setSpacing(0)
        self.plot = CurrentPlot()
        self.lane = RangeLane()
        pl.addWidget(self.plot)
        pl.addWidget(self.lane)
        root.addWidget(plot_frame, stretch=1)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_now = StatCard("Now (100 ms)", theme.AMBER)
        self.card_avg = StatCard("Average")
        self.card_peak = StatCard("Peak")
        self.card_min = StatCard("Minimum")
        self.card_volt = StatCard("DUT voltage", theme.BLUE)
        self.card_power = StatCard("Average power")
        for c in (self.card_now, self.card_avg, self.card_peak, self.card_min, self.card_volt,
                  self.card_power):
            cards.addWidget(c)
        root.addLayout(cards)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setFixedHeight(120)
        root.addWidget(self.log_view)
        self.setCentralWidget(central)

        sb = self.statusBar()
        self.st_conn = QLabel("Not connected")
        self.st_rate = QLabel("")
        self.st_pkts = QLabel("")
        self.st_errs = QLabel("")
        self.st_dev = QLabel("")
        self.st_ina = QLabel("")
        for w in (self.st_conn, self.st_rate, self.st_pkts, self.st_errs, self.st_ina, self.st_dev):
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
            transport = SimTransport() if info.kind == "sim" else SerialTransport(info.cmd_port, info.data_port)
            session = DeviceSession(transport)
            session.connect()
        except Exception as e:
            QMessageBox.critical(self, "Could not connect", str(e))
            return False
        self.session = session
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
        self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S')}  {text}")

    # ---------------------------------------------------------------- tick
    def _tick(self) -> None:
        s = self.session
        if not s:
            return
        entries = list(s.log)
        for e in entries[self._log_seen:]:
            self.log_view.appendPlainText(f"{time.strftime('%H:%M:%S', time.localtime(e.wall_time))}  {e.text}")
        self._log_seen = len(entries)
        if s.log.maxlen and len(entries) >= s.log.maxlen:
            s.log.clear()
            self._log_seen = 0

        seconds = float(self.window_box.currentData())
        bins = max(200, self.plot.width())
        w = s.buffer.window(seconds, bins)
        self.plot.update_window(w, seconds)
        self.plot.update_ina(s.ina_buffer.window(seconds, bins) if len(s.ina_buffer) else None)
        if w is not None:
            self.lane.update_lane(s, w.t_end - seconds, w.t_end)
        else:
            self.lane.clear_lane()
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
        self.st_errs.setText(f"lost {lost} · CRC {d.crc_errors} · gaps {s.buffer.gaps}")
        self.st_errs.setStyleSheet(f"color: {theme.RED if (lost or d.crc_errors) else theme.MUTED};")
        if s.status:
            st = s.status
            self.st_dev.setText(
                f"device drop {st.packets_dropped} · ovr {st.overruns} · "
                f"buf {st.buf_fill_permille / 10:.0f}% · {st.temp_c:.0f} °C")
        if s.streaming != (self.stream_btn.text() == "Stop"):
            self._sync_controls()

    def _update_cards(self, s: DeviceSession, seconds: float) -> None:
        """Fast extremes come from the ACS724; levels and averages from the
        INA3221 when it is there, because it is far more accurate."""
        _, acs_now = s.buffer.latest(0.1)
        _, acs_win = s.buffer.latest(seconds)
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
                           "ACS724" if len(acs_win) else "")
        self.card_volt.set(f"{float(v_now.mean()):.3f} V" if len(v_now) else "—",
                           "INA3221 CH3 bus" if len(v_now) else "")
        if len(ina_win) and len(v_win):
            self.card_power.set(fmt_power(float(ina_win.mean() * v_win.mean())), "INA3221")
        else:
            self.card_power.set("—")

    def closeEvent(self, event) -> None:
        self.disconnect_device()
        super().closeEvent(event)
