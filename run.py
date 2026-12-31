#!/usr/bin/env python3
"""Entry point for PKGi-PC desktop GUI."""

import sys
from PySide6.QtWidgets import QApplication

from pkgi_pc import __app_name__
from pkgi_pc.gui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
