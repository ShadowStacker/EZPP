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
    # Milestone 4: AUTO range, the lane and the DUT switch
    win.range_box.setCurrentIndex(win.range_box.findData("AUTO"))
    assert win.session.range_auto
    win.dut_btn.click()
    assert win.session.dut_on is False and win.dut_btn.text() == "DUT off"
    win.dut_btn.click()
    loop = QEventLoop()
    QTimer.singleShot(600, loop.quit)
    loop.exec()
    assert win.range_box.itemText(0).startswith("Range AUTO · ")
    assert win.session.dut_on is True
    win.close()
