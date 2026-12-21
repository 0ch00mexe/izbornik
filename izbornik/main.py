"""Entrypoint for the Изборник (izbornik) desktop application."""

from __future__ import annotations

import sys

from PyQt6.QtWidgets import QApplication

from .models import APP_DISPLAY_NAME, APP_NAME
from .ui import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_DISPLAY_NAME)
    app.setDesktopFileName(APP_NAME)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
