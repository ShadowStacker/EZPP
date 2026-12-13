"""Main window — milestone 2: connect, stream and view the ACS724 fast path."""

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

from . import theme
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


class StatCard(QFrame):
    def __init__(self, title: str, color: str = theme.TEXT) -> None:
        super().__init__()
        self.setObjectName("card")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        t = QLabel(title.upper())
        t.setObjectName("cardTitle")
        self.value = QLabel("—")
        self.value.setObjectName("cardValue")
        self.value.setStyleSheet(f"color: {color};")
        lay.addWidget(t)
        lay.addWidget(self.value)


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
        self.zero_btn.setToolTip("Treat the last second as 0 A (DUT off). Proper calibration comes later.")
        self.window_box = QComboBox()
        for w in WINDOWS:
            self.window_box.addItem(f"Window {w:g} s", w)
        self.window_box.setCurrentIndex(1)

        for w in (self.device_box, self.refresh_btn, self.connect_btn):
            tb.addWidget(w)
        tb.addSeparator()
        for w in (self.stream_btn, self.rate_box, self.devsim_chk, self.zero_btn):
            tb.addWidget(w)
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

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(12)

        plot_frame = QFrame()
        plot_frame.setObjectName("card")
        pl = QVBoxLayout(plot_frame)
        pl.setContentsMargins(8, 8, 8, 8)
        self.plot = CurrentPlot()
        pl.addWidget(self.plot)
        root.addWidget(plot_frame, stretch=1)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        self.card_now = StatCard("Now (100 ms)", theme.AMBER)
        self.card_avg = StatCard("Average (window)")
        self.card_peak = StatCard("Peak (window)")
        self.card_min = StatCard("Minimum (window)")
        self.card_supply = StatCard("ACS724 supply", theme.BLUE)
        for c in (self.card_now, self.card_avg, self.card_peak, self.card_min, self.card_supply):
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
        for w in (self.st_conn, self.st_rate, self.st_pkts, self.st_errs, self.st_dev):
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
        self.st_conn.setText(f"● {s.idn}" if s else "Not connected")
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

        _, now = s.buffer.latest(0.1)
        _, win = s.buffer.latest(seconds)
        now = now[np.isfinite(now)]
        win = win[np.isfinite(win)]
        self.card_now.value.setText(fmt_current(float(now.mean())) if len(now) else "—")
        self.card_avg.value.setText(fmt_current(float(win.mean())) if len(win) else "—")
        self.card_peak.value.setText(fmt_current(float(win.max())) if len(win) else "—")
        self.card_min.value.setText(fmt_current(float(win.min())) if len(win) else "—")
        self.card_supply.value.setText(f"{s.supply_V:.3f} V" if s.supply_V else "—")

        d = s.decoder.stats
        self.st_rate.setText(f"{s.rate_hz / 1000:g} kSPS · {s.data_rate_Bps() / 1e3:.0f} kB/s")
        self.st_pkts.setText(f"Packets {d.packets:,}")
        lost = d.lost_packets
        self.st_errs.setText(f"Lost {lost} · CRC errors {d.crc_errors} · Gaps {s.buffer.gaps}")
        self.st_errs.setStyleSheet(f"color: {theme.RED if (lost or d.crc_errors) else theme.MUTED};")
        if s.status:
            st = s.status
            self.st_dev.setText(
                f"Device: dropped {st.packets_dropped} · overruns {st.overruns} · "
                f"buffer {st.buf_fill_permille / 10:.0f}% · {st.temp_c:.1f} °C")
        if s.streaming != (self.stream_btn.text() == "Stop"):
            self._sync_controls()

    def closeEvent(self, event) -> None:
        self.disconnect_device()
        super().closeEvent(event)
