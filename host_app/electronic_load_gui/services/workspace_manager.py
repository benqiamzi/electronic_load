from PySide6.QtCore import QObject, QSettings, Signal


class WorkspaceManager(QObject):
    changed = Signal(int)
    KEYS = ("electronic_load", "usb_pd", "integrated_test")

    def __init__(self, parent: QObject, settings: QSettings | None = None) -> None:
        super().__init__(parent)
        self.settings = settings if settings is not None else QSettings("ElectronicLoad", "Host UI")
        active = self.settings.value("workspace/active")
        self.index = self.KEYS.index(active) if active in self.KEYS else 0

    def select(self, index: int) -> None:
        if not 0 <= index < len(self.KEYS) or index == self.index:
            return
        self.index = index
        self.settings.setValue("workspace/active", self.KEYS[index])
        self.changed.emit(index)
