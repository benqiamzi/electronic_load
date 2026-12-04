from __future__ import annotations

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pyqtgraph as pg
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

from . import __version__
from .main_window import MainWindow


def main() -> int:
    smoke_test = sys.argv[1:] == ["--smoke-test"]
    app = QApplication(sys.argv[:1] if smoke_test else sys.argv)
    app.setStyle("Fusion")
    font = app.font()
    font.setPixelSize(13)
    app.setFont(font)
    app.setApplicationName("STM32F411 电子负载上位机")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("ElectronicLoad")
    pg.setConfigOptions(antialias=True)
    if smoke_test:
        return _smoke_test(app)
    window = MainWindow()
    window.show()
    return app.exec()


def _smoke_test(app: QApplication) -> int:
    with TemporaryDirectory() as directory:
        settings = QSettings(str(Path(directory) / "smoke.ini"), QSettings.Format.IniFormat)
        window = MainWindow(settings=settings)
        window.show()
        app.processEvents()
        window.workspace_selector.menu().actions()[1].trigger()
        if window.workspace_stack.currentWidget() is not window.pd_workspace:
            window.close()
            return 1
        QTimer.singleShot(250, window.close)
        return app.exec()
