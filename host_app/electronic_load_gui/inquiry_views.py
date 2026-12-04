from PySide6.QtCore import QRegularExpression, Qt
from PySide6.QtGui import QFontDatabase, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit, QMenu, QPlainTextEdit,
    QSpinBox, QVBoxLayout,
)

from .services.source_inquiry import AUTH_INQUIRIES, INQUIRY_LABELS, InquiryRequest

_DIALOG_INQUIRIES = {
    "GET_STATUS", "GET_MANUFACTURER_INFO", "GET_COUNTRY_INFO", "DISCOVER_MODES",
    "GET_BATTERY_CAP", "GET_BATTERY_STATUS", "GET_CERTIFICATE", "CHALLENGE",
}


class SourceInquiryMenu(QMenu):
    def __init__(self, device, parent):
        super().__init__("向源端发送查询", parent)
        self._device = device
        self._actions = {}
        self._result = InquiryResultDialog(parent)
        for token in INQUIRY_LABELS:
            if token in AUTH_INQUIRIES:
                continue
            if token in ("GET_MANUFACTURER_INFO", "DISCOVER_IDENTITY"):
                self.addSeparator()
            self._add_inquiry(self, token)
        auth = self.addMenu("源端认证诊断")
        for token in AUTH_INQUIRIES:
            self._add_inquiry(auth, token)
        self.addSeparator()
        self.addAction("最近查询结果…", self._result.show)
        device.source_inquiry_changed.connect(self._result.display)
        self.set_available(False)

    def _add_inquiry(self, menu, token):
        action = menu.addAction(INQUIRY_LABELS[token])
        action.triggered.connect(lambda _checked: self.send(token))
        if token == "GET_PPS_STATUS":
            action.setToolTip("需要已协商 SPR PPS 供电档位")
        self._actions[token] = action

    def set_available(self, available):
        for action in self._actions.values():
            action.setEnabled(available)

    def send(self, token):
        if not self._actions[token].isEnabled():
            return
        arguments = ()
        if token in _DIALOG_INQUIRIES:
            dialog = InquiryParametersDialog(token, self.parentWidget())
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            arguments = dialog.arguments()
        self._device.send_source_inquiry.emit(InquiryRequest(token, arguments))
        self._result.show()
        self._result.raise_()


class InquiryParametersDialog(QDialog):
    def __init__(self, token, parent):
        super().__init__(parent)
        self.setWindowTitle(INQUIRY_LABELS[token].removesuffix("…"))
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        form = QFormLayout(self)
        self._read_arguments = lambda: ()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        send = buttons.button(QDialogButtonBox.StandardButton.Ok)
        send.setText("发送查询")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        def spin(label, low, high):
            editor = QSpinBox()
            editor.setRange(low, high)
            form.addRow(label, editor)
            return editor

        if token == "GET_STATUS":
            warning = QLabel("读取状态会清除源端的过流、过压和过温事件锁存标志。")
            warning.setWordWrap(True)
            form.addRow(warning)
        elif token == "GET_MANUFACTURER_INFO":
            target = QComboBox()
            target.addItems(("源端端口", "电池"))
            form.addRow("查询目标", target)
            reference = spin("电池编号", 0, 7)
            reference.setEnabled(False)
            target.currentIndexChanged.connect(lambda index: reference.setEnabled(index == 1))
            self._read_arguments = lambda: ("BATTERY", reference.value()) if target.currentIndex() else ("PORT",)
        elif token == "GET_COUNTRY_INFO":
            country = QLineEdit()
            country.setMaxLength(2)
            country.setValidator(QRegularExpressionValidator(QRegularExpression("[A-Za-z]{2}"), country))
            country.textChanged.connect(lambda _: send.setEnabled(country.hasAcceptableInput()))
            form.addRow("两位国家／地区代码", country)
            send.setEnabled(False)
            self._read_arguments = lambda: (country.text().upper(),)
        elif token == "DISCOVER_MODES":
            svid = spin("SVID", 1, 65535)
            svid.setDisplayIntegerBase(16)
            svid.setPrefix("0x")
            self._read_arguments = lambda: (svid.value(),)
        elif token == "GET_CERTIFICATE":
            slot = spin("证书槽位", 0, 7)
            offset = spin("偏移（字节）", 0, 4095)
            length = spin("长度（字节）", 1, 256)
            length.setValue(128)
            offset.valueChanged.connect(lambda value: length.setMaximum(min(256, 4096 - value)))
            self._read_arguments = lambda: (slot.value(), offset.value(), length.value())
        elif token == "CHALLENGE":
            slot = spin("证书槽位", 0, 7)
            self._read_arguments = lambda: (slot.value(),)
        elif token in ("GET_BATTERY_CAP", "GET_BATTERY_STATUS"):
            reference = spin("电池编号", 0, 7)
            self._read_arguments = lambda: (reference.value(),)
        form.addRow(buttons)

    def arguments(self):
        return self._read_arguments()


class InquiryResultDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("源端查询结果")
        self.setWindowFlag(Qt.WindowType.WindowContextHelpButtonHint, False)
        self.resize(490, 290)
        layout = QVBoxLayout(self)
        self._status = QLabel("暂无源端查询结果")
        self._status.setTextFormat(Qt.TextFormat.PlainText)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._payload = QPlainTextEdit()
        self._payload.setReadOnly(True)
        self._payload.setAccessibleName("源端响应十六进制")
        self._payload.setPlaceholderText("等待查询结果，响应内容将以十六进制显示")
        self._payload.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        layout.addWidget(self._payload, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)

    def display(self, result):
        request, status, body = result.request, result.status, result.payload
        if request is None:
            self._status.setText("暂无源端查询结果")
        else:
            label = INQUIRY_LABELS.get(request.token, request.token).removesuffix("…")
            summary = f"{label} · {result.message}"
            if status is not None:
                summary += f"\n请求 #{status.request_id} · {status.outcome} · {status.response_length} 字节"
            self._status.setText(summary)
        self._payload.setPlainText("\n".join(body[i:i + 16].hex(" ").upper() for i in range(0, len(body), 16)) if body else "")
