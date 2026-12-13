"""Smoke test: the main window starts, connects to the simulator and plots."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


def test_main_window_with_simulator():
    from PySide6.QtCore import QEventLoop, QTimer

    from ezpp.ui import theme
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow()
    win.show()
    assert win.connect_device(SIM_ENTRY)
    win.toggle_stream()
    loop = QEventLoop()
    QTimer.singleShot(1200, loop.quit)
    loop.exec()
    assert win.session.samples > 50_000
    assert win.card_peak.value.text().endswith("mA")
    win.close()
