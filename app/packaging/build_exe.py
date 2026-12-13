"""Build the desktop app with PyInstaller.

    pip install -e "app[exe]"
    python app/packaging/build_exe.py

On Windows this makes app/dist/EZPP/EZPP.exe (a folder: it starts much faster
than a single self-extracting .exe) and app/dist/EZPP-<version>-windows.zip.
It works the same on Linux and macOS, for that platform. Check a build with

    app/dist/EZPP/EZPP --self-test report.txt      (exit code 0 = all well)
"""

from __future__ import annotations

import os
import platform
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)


def make_icon(path: str) -> str:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication

    from ezpp.ui.icon import render
    app = QGuiApplication.instance() or QGuiApplication([])   # Qt needs one to draw
    ok = render(256).save(path)
    app.processEvents()
    if not ok:
        raise RuntimeError(f"could not write {path}")
    return path


# Not needed by the app; pyarrow (Parquet export) alone is ~160 MB, so the
# .exe leaves Parquet out: install the app with pip for that.
EXCLUDE = ["tkinter", "matplotlib", "IPython", "pytest", "pyarrow", "pandas", "PIL",
           "cryptography", "lxml", "PyInstaller"]


def prune_filters(app_dir: str) -> None:
    """Recordings use LZ4 only: drop hdf5plugin's other filters (~180 MB)."""
    for root, _dirs, files in os.walk(app_dir):
        if os.path.basename(root) == "plugins" and "hdf5plugin" in root:
            for f in files:
                if "lz4" not in f.lower():
                    os.remove(os.path.join(root, f))


def main() -> int:
    import PyInstaller.__main__

    from ezpp import __version__

    build = os.path.join(APP, "build")
    dist = os.path.join(APP, "dist")
    os.makedirs(build, exist_ok=True)
    icon = make_icon(os.path.join(build, "ezpp.ico" if os.name == "nt" else "ezpp.png"))
    PyInstaller.__main__.run([
        os.path.join(HERE, "ezpp_launcher.py"),
        "--name", "EZPP", "--noconfirm", "--clean", "--windowed",
        "--icon", icon,
        "--distpath", dist, "--workpath", build, "--specpath", build,
        # HDF5 compression filters are plugins loaded at run time; pyqtgraph
        # imports some of its modules by name.
        "--collect-all", "hdf5plugin",
        "--collect-submodules", "pyqtgraph",
        "--collect-data", "pyqtgraph",
        *[a for m in EXCLUDE for a in ("--exclude-module", m)],
    ])
    prune_filters(os.path.join(dist, "EZPP"))
    osname = {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux")
    archive = shutil.make_archive(os.path.join(dist, f"EZPP-{__version__}-{osname}"), "zip",
                                  dist, "EZPP")
    print(f"built {os.path.join(dist, 'EZPP')} and {archive}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
