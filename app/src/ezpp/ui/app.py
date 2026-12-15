"""Entry point: `ezpp` or `python -m ezpp`."""

from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from ezpp import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ezpp", description="EZPP — Easy Power Profiler")
    ap.add_argument("--sim", action="store_true", help="connect to the built-in simulator and start streaming")
    ap.add_argument("--screenshot", metavar="PNG", help="save a screenshot after --seconds and exit (for testing)")
    ap.add_argument("--seconds", type=float, default=3.0, help="delay before --screenshot (default 3)")
    ap.add_argument("--self-test", metavar="REPORT", help="check this installation without "
                    "hardware, write a report and exit (0 = all well)")
    ap.add_argument("--version", action="version", version=f"ezpp {__version__}")
    args = ap.parse_args(argv)
    if args.self_test:
        from ezpp.selftest import run
        return run(args.self_test)

    import pyqtgraph as pg

    from . import theme
    from .main_window import SIM_ENTRY, MainWindow

    pg.setConfigOptions(antialias=True)
    from .icon import app_icon

    app = QApplication(sys.argv[:1])
    app.setApplicationName("EZPP")
    app.setWindowIcon(app_icon())
    theme.apply(app)
    win = MainWindow()
    win.show()

    if args.sim:
        win.device_box.setCurrentIndex(win.device_box.count() - 1)
        if win.connect_device(SIM_ENTRY):
            win.toggle_stream()

    if args.screenshot:
        def shoot() -> None:
            win.grab().save(args.screenshot)
            win.close()
            app.quit()
        QTimer.singleShot(int(args.seconds * 1000), shoot)

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
