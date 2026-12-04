from dataclasses import asdict
import json

from PySide6.QtCore import QIODevice, QSaveFile, QSize, Qt
from PySide6.QtGui import QFont, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDoubleSpinBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QStyle, QStyledItemDelegate,
    QStyleOptionViewItem, QVBoxLayout,
)

from .services.sink_capabilities import SINK_FIRMWARE, SinkRequest, SinkSnapshot
from .theme import set_tone

_PDO_ROLE = Qt.ItemDataRole.UserRole
_DETAIL_ROLE = Qt.ItemDataRole.UserRole + 1
_PDO_TITLES = {"FIXED": "Fixed", "SPR_PPS": "SPR PPS", "SPR_AVS": "SPR AVS", "EPR_AVS": "EPR AVS",
               "VARIABLE": "Variable", "BATTERY": "Battery"}


class PdoItemDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, self.row_height())

    def row_height(self):
        return self.parent().fontMetrics().height() * 2 + 16

    def paint(self, painter, option, index):
        item = QStyleOptionViewItem(option)
        self.initStyleOption(item, index)
        title, item.text = item.text, ""
        item.showDecorationSelected = True
        item.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, item, painter, item.widget)

        font = QFont(item.font)
        line_height = item.fontMetrics.height()
        title_rect = item.rect.adjusted(12, (item.rect.height() - 2 * line_height) // 2, -12, 0)
        title_rect.setHeight(line_height)
        detail_rect = title_rect.translated(0, line_height)
        selected = bool(item.state & QStyle.StateFlag.State_Selected)
        primary = QPalette.ColorRole.HighlightedText if selected else QPalette.ColorRole.Text
        secondary = primary if selected else QPalette.ColorRole.PlaceholderText
        alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter

        painter.save()
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(item.palette.color(primary))
        painter.drawText(title_rect, alignment, title)
        painter.setFont(item.font)
        painter.setPen(item.palette.color(secondary))
        detail = item.fontMetrics.elidedText(index.data(_DETAIL_ROLE), Qt.TextElideMode.ElideRight, detail_rect.width())
        painter.drawText(detail_rect, alignment, detail)
        painter.restore()


class SinkPdoDialog(QDialog):
    def __init__(self, device, parent):
        super().__init__(parent)
        self.setWindowTitle("PDO选择")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.setMinimumWidth(408)
        self._device = device
        self._ready = False
        self._inquiry_busy = False
        self._snapshot = SinkSnapshot()
        self._listed_pdos = ()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        self.status = self._message("caption")
        bar.addWidget(self.status, 1)
        self.refresh = QPushButton("刷新档位")
        self.refresh.setAutoDefault(False)
        self.refresh.clicked.connect(device.read_sink_capabilities.emit)
        bar.addWidget(self.refresh)
        layout.addLayout(bar)
        self.pdo_list = QListWidget()
        self.pdo_list.setObjectName("pdoChoices")
        self.pdo_list.setAccessibleName("源端供电档位")
        self.pdo_list.setItemDelegate(PdoItemDelegate(self.pdo_list))
        self.pdo_list.setUniformItemSizes(True)
        self.pdo_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.pdo_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerItem)
        self.pdo_list.currentItemChanged.connect(self._select_pdo)
        layout.addWidget(self.pdo_list, 1)

        controls = QGridLayout()
        controls.setHorizontalSpacing(12)
        controls.setVerticalSpacing(4)
        controls.setColumnStretch(0, 1)
        controls.setColumnStretch(1, 1)
        voltage_label = QLabel("电压")
        self.voltage = self._spin(" V")
        voltage_label.setBuddy(self.voltage)
        current_label = QLabel("电流")
        self.current = self._spin(" A")
        current_label.setBuddy(self.current)
        self.voltage_range = self._message("caption")
        self.current_range = self._message("caption")
        for column, widgets in enumerate(((voltage_label, self.voltage, self.voltage_range),
                                          (current_label, self.current, self.current_range))):
            for row, widget in enumerate(widgets):
                controls.addWidget(widget, row, column)
        layout.addLayout(controls)
        self.request_hint = self._message("caption")
        layout.addWidget(self.request_hint)
        self.request_result = self._message("summary")
        layout.addWidget(self.request_result)

        footer = QHBoxLayout()
        self.save_result = QPushButton("保存请求结果…")
        self.save_result.clicked.connect(self._save_result)
        self.close_button = QPushButton("关闭")
        self.close_button.clicked.connect(self.reject)
        self.request_button = QPushButton("设置 PDO…")
        self.request_button.setProperty("variant", "primary")
        self.request_button.clicked.connect(self._confirm_request)
        for button in (self.save_result, self.close_button, self.request_button):
            button.setAutoDefault(False)
        footer.addWidget(self.save_result)
        footer.addStretch(1)
        footer.addWidget(self.close_button)
        footer.addWidget(self.request_button)
        layout.addLayout(footer)
        self.voltage.valueChanged.connect(self._update_controls)
        self.current.valueChanged.connect(self._update_controls)
        device.changed.connect(self._device_changed)
        device.sink_capabilities_changed.connect(self._received)
        self._received(SinkSnapshot())
        self.resize(468, self.sizeHint().height())

    def showEvent(self, event):
        super().showEvent(event)
        row_height = self.pdo_list.itemDelegate().row_height()
        self.pdo_list.setMinimumHeight(4 * row_height + 2 * self.pdo_list.frameWidth())
        if self._ready and not self._snapshot.busy:
            self._device.read_sink_capabilities.emit()

    @staticmethod
    def _message(role):
        label = QLabel()
        label.setProperty("role", role)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _spin(suffix):
        editor = QDoubleSpinBox()
        editor.setDecimals(3)
        editor.setSuffix(suffix)
        editor.setAlignment(Qt.AlignmentFlag.AlignRight)
        editor.setKeyboardTracking(False)
        return editor

    def _device_changed(self, state):
        self._inquiry_busy = state.inquiry_busy
        ready = (state.connection == "connected" and state.firmware == SINK_FIRMWARE
                 and state.role == "SINK" and not state.role_changing)
        if ready != self._ready:
            self._ready = ready
            self._received(SinkSnapshot())
            if ready and self.isVisible():
                self._device.read_sink_capabilities.emit()
        self._update_controls()

    def _received(self, snapshot):
        self._snapshot = snapshot if self._ready else SinkSnapshot()
        if not self._snapshot.busy:
            self._set_pdos(self._snapshot.pdos)
        self.refresh.setEnabled(self._ready and not snapshot.busy)
        self.pdo_list.setEnabled(self._ready and not snapshot.busy)
        if not self._ready:
            message = "连接受支持的 DRPD 后，从工具栏「模式」选择 SINK"
        elif snapshot.busy and not snapshot.requesting:
            message = "正在读取 Source PDO 和当前协商状态"
        elif snapshot.error:
            message = snapshot.error
        elif snapshot.negotiated_mv is not None:
            message = (f"协商值 {snapshot.negotiated_type} · {snapshot.negotiated_mv / 1000:g} V · "
                       f"{snapshot.negotiated_ma / 1000:g} A · 最近请求 {snapshot.request_status} · 错误码 {snapshot.sink_error}")
        else:
            message = "可读取当前 Source 能力和已有协商结果"
        self.status.setText(message)
        attempt = self._snapshot.attempt
        message = self._snapshot.request_message
        if attempt is not None and attempt.frames:
            frames = " / ".join(f"{name} #{index}" for name, index in attempt.frames)
            message += f"\n捕获帧 {frames}"
        self.request_result.setText(message)
        self.request_result.setVisible(bool(self._snapshot.request_message))
        self.save_result.setVisible(attempt is not None and bool(attempt.result))
        self._update_controls()

    def _set_pdos(self, pdos):
        if pdos == self._listed_pdos:
            return
        previous = self._selected_pdo()
        self._listed_pdos = pdos
        self.pdo_list.clear()
        for pdo in pdos:
            title = f"#{pdo.position} {_PDO_TITLES[pdo.kind]}"
            detail = f"{pdo.minimum_v:.2f} V" if pdo.minimum_v == pdo.maximum_v else f"{pdo.minimum_v:.2f}–{pdo.maximum_v:.2f} V"
            if pdo.high_range_current_a is not None:
                detail += f" / {pdo.current_a:.2f} A (≤15 V) · {pdo.high_range_current_a:.2f} A (>15 V)"
            elif pdo.current_a is not None:
                detail += f" / {pdo.current_a:.2f} A"
            elif pdo.power_w is not None:
                detail += f" / {pdo.power_w:g} W"
            item = QListWidgetItem(title)
            item.setData(_DETAIL_ROLE, detail)
            item.setData(_PDO_ROLE, pdo)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f"{title}  {detail}")
            item.setToolTip(f"{title} · {detail}")
            self.pdo_list.addItem(item)
        if pdos:
            self.pdo_list.setCurrentRow(pdos.index(previous) if previous in pdos else 0)

    def _selected_pdo(self):
        item = self.pdo_list.currentItem()
        return item.data(_PDO_ROLE) if item is not None else None

    def _select_pdo(self):
        pdo = self._selected_pdo()
        if pdo is not None and (steps := pdo.request_steps) is not None:
            voltage_step, current_step = steps
            self.voltage.setRange(pdo.minimum_v, pdo.maximum_v)
            self.voltage.setSingleStep((voltage_step or 100) / 1000)
            self.voltage.setValue(pdo.minimum_v)
            self.current.setSingleStep(current_step / 1000)
            self.current.setRange(0, max(pdo.current_a or 0, pdo.high_range_current_a or 0))
            self.current.setValue(current_step / 1000)
        else:
            self.voltage.setRange(0, 0)
            self.current.setRange(0, 0)
        self._update_controls()

    def _make_request(self, pdo):
        return SinkRequest(pdo, round(self.voltage.value() * 1000), round(self.current.value() * 1000))

    def _update_controls(self):
        pdo = self._selected_pdo()
        steps = pdo.request_steps if pdo is not None else None
        editable = self._ready and steps is not None and not self._snapshot.busy and not self._inquiry_busy
        self.voltage.setEnabled(editable)
        self.voltage.setReadOnly(steps is None or steps[0] == 0)
        self.current.setEnabled(editable)
        valid = False
        hint = voltage_range = current_range = ""
        if steps is not None:
            request = self._make_request(pdo)
            minimum = steps[1] / 1000
            maximum = pdo.current_limit_ma(request.voltage_mv) / 1000
            voltage_range = (f"{pdo.minimum_v:g}–{pdo.maximum_v:g} V · {steps[0]} mV 步进"
                             if steps[0] else "固定电压")
            current_range = (f"{minimum:g}–{maximum:g} A · {steps[1]} mA 步进"
                             if maximum >= minimum else "此电压无可用请求电流")
            try:
                request.validate()
                valid = True
            except ValueError as error:
                hint = str(error)
        elif pdo is not None:
            hint = "该档位仅供查看。可手动请求 SPR Fixed、PPS 和 AVS"
        if self._inquiry_busy:
            hint = "源端查询进行中，完成后可设置供电档位"
        self.request_button.setEnabled(editable and valid)
        self.voltage_range.setText(voltage_range)
        self.current_range.setText(current_range)
        self.request_hint.setText(hint)
        self.request_hint.setVisible(bool(hint))
        set_tone(self.request_hint, "error" if steps is not None else "muted")

    def _confirm_request(self):
        pdo = self._selected_pdo()
        if not self.request_button.isEnabled() or pdo is None:
            return
        request = self._make_request(pdo)
        request.validate()
        message = (f"档位 {pdo.position} · {pdo.kind} · {request.voltage_mv / 1000:g} V · "
                   f"{request.current_ma / 1000:g} A\n\n"
                   "请求可能改变 VBUS。请确认台架和已连接设备允许该电压及电流。")
        if QMessageBox.question(self, "确认请求供电档位", message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self._device.request_sink_pdo.emit(request)

    def _save_result(self):
        attempt = self._snapshot.attempt
        if attempt is None or not attempt.result:
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存供电档位请求", "sink-request.json", "JSON (*.json)")
        if path:
            payload = (json.dumps(asdict(attempt), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            output = QSaveFile(path)
            if (not output.open(QIODevice.OpenModeFlag.WriteOnly) or output.write(payload) != len(payload)
                    or not output.commit()):
                QMessageBox.warning(self, "无法保存供电档位请求", output.errorString())
