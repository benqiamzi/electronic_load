from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHBoxLayout, QLabel, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget

from .services.sink_capabilities import SinkSnapshot
from .theme import PLACEHOLDER


class SinkCapabilitiesPage(QWidget):
    def __init__(self, device, parent=None):
        super().__init__(parent)
        self._ready = False
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.status = QLabel("等待 DRPD 进入 SINK 就绪状态")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        bar.addWidget(self.status, 1)
        self.refresh = QPushButton("读取当前 Source PDO")
        self.refresh.setEnabled(False)
        self.refresh.clicked.connect(device.read_sink_capabilities.emit)
        bar.addWidget(self.refresh)
        layout.addLayout(bar)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("档位", "类型", "最低电压 V", "最高电压 V", "最大电流 A", "最大功率 W"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        device.changed.connect(self._device_changed)
        device.sink_capabilities_changed.connect(self._received)

    def _device_changed(self, state):
        ready = (state.connection == "connected" and state.firmware == "1.0.0-beta.1"
                 and state.role == "SINK" and not state.role_changing)
        if ready != self._ready:
            self._ready = ready
            self._received(SinkSnapshot())

    def _received(self, snapshot):
        self.table.setRowCount(len(snapshot.pdos) if self._ready else 0)
        for i, pdo in enumerate(snapshot.pdos if self._ready else ()):
            current = self._show(pdo.current_a)
            if pdo.high_range_current_a is not None:
                current = f"{current} (≤15 V) / {pdo.high_range_current_a:g} (>15 V)"
            fields = (str(pdo.position), pdo.kind, self._show(pdo.minimum_v), self._show(pdo.maximum_v),
                      current, self._show(pdo.power_w))
            for col, value in enumerate(fields):
                self.table.setItem(i, col, QTableWidgetItem(value))
        self.table.resizeColumnsToContents()
        self.refresh.setEnabled(self._ready and not snapshot.busy)
        if not self._ready:
            message = "等待受支持的 DRPD 进入 SINK 就绪状态"
        elif snapshot.busy:
            message = "正在读取 Source PDO 和当前协商状态"
        elif snapshot.error:
            message = snapshot.error
        elif snapshot.negotiated_mv is not None:
            message = (f"协商值 {snapshot.negotiated_type} · {snapshot.negotiated_mv / 1000:g} V · "
                       f"{snapshot.negotiated_ma / 1000:g} A · 最近请求 {snapshot.request_status} · 错误码 {snapshot.sink_error}")
        else:
            message = "可读取当前 Source 能力和已有协商结果"
        self.status.setText(message)

    @staticmethod
    def _show(value):
        return PLACEHOLDER if value is None else f"{value:g}"
