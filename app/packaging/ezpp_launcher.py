"""Entry point for the frozen app (PyInstaller)."""

import multiprocessing
import sys

from ezpp.ui.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
