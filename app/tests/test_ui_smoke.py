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


def test_calibration_wizard_with_simulator(tmp_path):
    from PySide6.QtCore import QSettings

    from ezpp.device.simulator import SimTransport
    from ezpp.ui import theme
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    SimTransport.eeprom.clear()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow(QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat))
    win.show()
    assert win.connect_device(SIM_ENTRY)
    s = win.session
    assert win.st_cal.text() == "uncalibrated"
    wiz = win.open_calibration()
    wiz.time_scale = 0.12

    def measure():
        wiz.measure_btn.click()
        for _ in range(60):
            wait(50)
            if not wiz._measuring:
                return

    # 1: zero, DUT off, the simulator's "multimeter" says 4.000 V
    assert s.dut_on is False and s.range == "LOW" and wiz.dmm.text() == "4.000 V"
    measure()
    assert wiz.cal.zero is not None and wiz.table.rowCount() >= 4
    # 2–4: two loads per range
    for step, loads in ((1, ("3.3", "8")), (2, ("33", "70")), (3, ("150", "400"))):
        wiz.next_btn.click()
        assert wiz._step == step and s.range == ("LOW", "MID", "HIGH")[step - 1]
        for ma in loads:
            wiz.sim_load.setText(ma)
            wiz.sim_set.click()
            wait(150)
            measure()
        assert wiz.table.rowCount() == 2, wiz.status.text()
        after = float(wiz.table.item(0, 4).text().rstrip("%"))
        assert abs(after) < 0.05, wiz.table.item(0, 4).text()
    wiz.next_btn.click()                       # 5: ACS724
    assert "mV/A" in wiz.fit.text()
    wiz.next_btn.click()                       # 6: review
    assert wiz.next_btn.text() == "Save to device" and wiz.next_btn.isEnabled()
    wiz.note.setText("wizard test")
    wiz.next_btn.click()
    assert "Saved" in wiz.status.text(), wiz.status.text()
    assert s.calibration.source == "eeprom" and s.calibration.note == "wizard test"
    assert s.ina.channels[1].gain == pytest.approx(1 / 1.0034, rel=1e-3)
    wiz.close_btn.click()
    wait(50)
    assert s.dut_on is True and s.range == "HIGH" and not s.streaming
    assert s.command("SIM:WAVE?") == "1"
    assert win.st_cal.text().startswith("cal ")
    win.close()


def test_record_and_view(tmp_path):
    from PySide6.QtCore import QSettings

    from ezpp.ui import theme
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow(QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat))
    win.show()
    assert win.connect_device(SIM_ENTRY)
    win.tabs.uart.capture.setChecked(True)
    path = win.start_recording(str(tmp_path / "recs"), "node 7", "smoke test")
    assert path and path.endswith("_node_7.h5") and win.session.streaming
    wait(2600)
    assert win.rec_btn.text().startswith("■ 0:0") and win.rec_btn.objectName() == "recording"
    win.rec_btn.click()                                   # stop recording (the stream goes on)
    assert win.session.recorder is None and win.session.streaming
    assert win.rec_btn.text() == "● Rec"
    win.toggle_stream()
    view = win.open_recording(path)
    assert view is not None
    wait(100)
    d = view.rec.duration_s
    assert d > 2.0 and "SHOWING" in view.span_label.text()
    assert view.c_avg.value.text().endswith("A") and view.c_charge.value.text() != "—"
    assert view.tabs.uart.model.rowCount() >= 3 and view.tabs.events.model.rowCount() >= 3
    # Zoom in on the transmission, through the log: raw samples
    row = next(i for i, e in enumerate(view.tabs.uart.model.items) if e.hits)
    view.zoom(0.001)
    view.tabs.uart.table.clicked.emit(view.tabs.uart.proxy.index(row, 2))
    wait(100)
    t0, t1 = view.view_range()
    assert t1 - t0 < 0.05 and t0 < view._cursor < t1
    assert "raw samples" in view.span_label.text()
    view.fit_all()
    assert "overview" in view.span_label.text()
    view.close()
    win.close()


def test_capture_modes_states_and_fusion_in_the_ui(tmp_path):
    from PySide6.QtCore import QSettings

    from ezpp.record.capture import CaptureConfig
    from ezpp.ui import theme
    from ezpp.ui.capture_dialog import CaptureDialog
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow(QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat))
    win.show()
    assert win.connect_device(SIM_ENTRY)
    s = win.session
    # The setup dialog: presets fill it in, the summary follows
    dlg = CaptureDialog(CaptureConfig(), str(tmp_path), "", ["tx-start", "fault"], True, win)
    dlg.preset.setCurrentIndex(dlg.preset.findData("TX burst"))
    assert dlg.config().then_rule == "tx-start" and dlg.start_btn.text() == "Arm trigger"
    assert dlg.summary.text().startswith("Wait for I > 50 mA")
    dlg.mode.setCurrentIndex(dlg.mode.findData("interval"))
    assert dlg.int_box.isVisibleTo(dlg) and not dlg.trig_box.isVisibleTo(dlg)
    dlg.close()
    # Triggered: every rise above 5 mA (BLE spike at 0.48 s, wake-up at 0.80 s), two captures
    cfg = CaptureConfig(mode="triggered", source="CURRENT", level_mA=5, hyst_mA=1, pre_s=0.1,
                        post_s=0.25, holdoff_s=0.2, stop_captures=2)
    path = win.start_recording(str(tmp_path / "recs"), "trig test", capture=cfg)
    assert path and win.rec_btn.text().startswith("■ TRIG 0")
    for _ in range(60):
        wait(100)
        if s.recorder is None:
            break
    assert s.recorder is None and "2 captures" in "".join(e.text for e in s.log)
    assert any(e.kind == "Trigger" for e in s.events.snapshot())
    wait(700)                                                  # states are classified twice a second
    names = [win.tabs.states.table.item(r, 0).text()
             for r in range(win.tabs.states.table.rowCount())]
    assert "Sleep" in names and "BLE" in names
    assert s.fused_buffer.latest(1.0)[1].size > 50_000
    win.toggle_stream()
    view = win.open_recording(path)
    wait(200)
    assert view.captures.rowCount() == 2
    assert float(view.captures.item(0, 2).text()) == pytest.approx(0.476, abs=0.01)
    view._capture_clicked(1, 0)
    wait(100)
    t0, t1 = view.view_range()
    assert t1 - t0 < 0.5 and "raw samples" in view.span_label.text()
    assert view.state_lane._bands.opts["x0"] is not None
    view.close()
    win.close()


def test_export_dialog_and_compare_window(tmp_path):
    import csv
    import json

    from PySide6.QtCore import QSettings

    from ezpp.ui import theme
    from ezpp.ui.export_dialog import ExportDialog
    from ezpp.ui.main_window import SIM_ENTRY, MainWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app)
    win = MainWindow(QSettings(str(tmp_path / "ezpp.ini"), QSettings.IniFormat))
    win.show()
    assert win.connect_device(SIM_ENTRY)
    win.tabs.uart.capture.setChecked(True)
    folder = str(tmp_path / "recs")
    paths = []
    for load in (0, 1):
        win.session.command(f"SIM:LOAD {load}")
        paths.append(win.start_recording(folder, f"load {load}"))   # starts the stream
        wait(5100)
        win.toggle_stream()            # stop: the next recording starts the cycle afresh
    view = win.open_recording(paths[0])
    wait(100)
    # Selection and the export dialog
    view.set_selection(0.5, 2.5)
    assert view.c_span.value.text() == "2.00 s"
    dlg = ExportDialog(view)
    assert dlg.scope_key() == "sel" and "2 s" in dlg.scope.button(2).text()
    files = dlg.run(str(tmp_path / "sel.csv"))
    assert len(files) == 2
    rows = [r for r in csv.reader(open(files[0])) if r and not r[0].startswith("#")]
    assert len(rows) == 2001                              # header + 2000 rows of 1 ms
    dlg = ExportDialog(view)
    dlg.fmt.button(2).setChecked(True)                    # summary JSON
    (p,) = dlg.run(str(tmp_path / "sel.json"))
    assert json.load(open(p))["duration_s"] == pytest.approx(2.0)
    dlg = ExportDialog(view)
    dlg.fmt.button(3).setChecked(True)                    # plot image
    (p,) = dlg.run(str(tmp_path / "sel.png"))
    from PySide6.QtGui import QImage
    assert QImage(p).width() >= 800
    view.close()
    # Compare the two recordings aligned on tx-start
    cmp = win.open_compare(paths)
    wait(100)
    assert cmp.table.rowCount() >= 6
    avg = {cmp.table.item(r, 0).text(): cmp.table.item(r, 3).text() for r in range(cmp.table.rowCount())}
    assert avg["Average current"].startswith("+")          # B draws 1 mA more
    assert avg["Cycles averaged"] == ""
    out = cmp.export(str(tmp_path / "cmp.csv"))
    assert len(out) == 2 and len(open(out[0]).read().splitlines()) > 3000
    cmp.close()
    win.close()
