"""Smoke test: the main window starts, connects to the simulator and plots."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")


def wait(ms):
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def test_main_window_with_simulator(tmp_path):
    from PySide6.QtCore import QEventLoop, QSettings, QTimer

    from ezpp.ui import theme
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow(QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat))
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


def test_serial_log_markers_and_rules(tmp_path):
    from PySide6.QtCore import QSettings

    from ezpp.ui import theme
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    settings = QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat)
    win = MainWindow(settings)
    win.show()
    assert win.connect_device(SIM_ENTRY)
    s = win.session
    pane = win.tabs.uart
    pane.capture.setChecked(True)
    assert s.uart_on and settings.value("uart/on") in (True, "true")
    # Markers through the rules dialog: M0 "TX", M1 "RX"
    dlg = win.edit_rules()
    dlg.marker_on[0].setChecked(True)
    dlg.marker_on[1].setChecked(True)
    dlg.marker_name[0].setText("TX")
    dlg.test_line.setText("DEBUG | 01:02:03 3 [RadioIf] Started Tx (id=0x1234abcd len=48)")
    assert dlg.test_result.text().startswith("✓ tx-start · 0x1234abcd")
    dlg._accept()
    assert s.marker_mask == 3 and s.marker_names[0] == "TX"
    win.toggle_stream()
    wait(2200)
    assert pane.model.rowCount() >= 4 and win.tabs.events.model.rowCount() >= 4
    assert win.lanes.isVisible() and win.lanes.height() >= 3 * 20
    assert any("tx-start" in (e.hits[0].rule if e.hits else "") for e in pane.model.items)
    # Click a line: the view stops following and centres on it
    row = next(i for i, e in enumerate(pane.model.items) if e.hits)
    pane.table.clicked.emit(pane.proxy.index(row, 2))
    assert not win.live_btn.isHidden() and win._cursor == pane.model.items[row].t
    wait(100)
    win.live_btn.click()
    assert win._view_end is None and win.live_btn.isHidden()
    # Filter
    pane.only_hits.setChecked(True)
    assert 0 < pane.proxy.rowCount() < pane.model.rowCount()
    win.toggle_stream()
    win.close()
    # Settings survive for the next start
    win2 = MainWindow(settings)
    assert win2.connect_device(SIM_ENTRY)
    assert win2.session.marker_mask == 3 and win2.session.uart_on
    assert win2.session.marker_names[0] == "TX"
    win2.close()
