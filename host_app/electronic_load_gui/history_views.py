from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)


class HistoryPage(QWidget):
    request = Signal(str, object, object)

    def __init__(self, active_capture, replay_path, parent=None):
        super().__init__(parent)
        self._active_capture = active_capture
        self._replay_path = replay_path
        self._serial = 0
        self._current_query = 0
        self._page_cursors = [0]
        self._rows = []
        self._before = ""
        self._session_rows = []
        self._imported = None
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.sessions_box = QComboBox()
        self.sessions_box.setAccessibleName("历史会话")
        self.sessions_box.currentIndexChanged.connect(self.search)
        bar.addWidget(self.sessions_box, 1)
        self._button(bar, "刷新", self.refresh)
        self.older = self._button(bar, "更早轮次", self._older)
        self._button(bar, "删除会话", self._delete)
        self._menu(bar, "会话包", (("导出会话包…", self._export_session), ("导入会话包…", self._choose_session)))
        self._menu(bar, "数据库", (
            ("完整性检查", lambda: self.request.emit("storage_check", None, None)),
            ("备份…", self._backup_database), ("从备份恢复…", self._restore_database),
        ))
        layout.addLayout(bar)
        filters = QHBoxLayout()
        self.keyword = QLineEdit(placeholderText="消息、诊断代码或备注")
        self.keyword.returnPressed.connect(self.search)
        self.start = QLineEdit(placeholderText="起始 µs")
        self.end = QLineEdit(placeholderText="结束 µs")
        self.flagged = QCheckBox("已标记")
        for item in (self.keyword, self.start, self.end, self.flagged):
            filters.addWidget(item)
        self._button(filters, "查询", self.search)
        layout.addLayout(filters)
        categories = QHBoxLayout()
        endpoints = ("Source", "Sink", "Cable", "Port")
        self._categories = {}
        for key, label, options in (
            ("sender", "全部发送端", endpoints), ("receiver", "全部接收端", endpoints),
            ("sop", "全部 SOP", ("SOP", "SOP'", "SOP''", "Hard Reset", "Cable Reset")),
            ("crc", "全部 CRC", ("valid", "invalid", "unavailable")),
            ("state", "全部状态", ("valid", "complete", "invalid", "partial", "pending", "unsupported", "context_missing")),
            ("event_type", "全部事件", ("Attach", "Detach", "Hard Reset", "Cable Reset", "Protocol Error",
                                       "Sync Trigger", "OVP", "OCP", "Source Found", "Sink Error", "Sink Warning", "Firmware Event")),
        ):
            box = QComboBox()
            box.setAccessibleName(label)
            box.addItem(label, "")
            for option in options:
                box.addItem(option, option)
            box.currentIndexChanged.connect(self.search)
            self._categories[key] = box
            categories.addWidget(box)
        self._button(categories, "清除", self._clear)
        layout.addLayout(categories)
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(("帧", "设备 µs", "发送", "接收", "SOP", "消息", "CRC", "事件", "备注"))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        actions.addWidget(self.status, 1)
        self.previous = self._button(actions, "上一页", self._previous)
        self.next = self._button(actions, "下一页", self._next)
        self._button(actions, "打开原始记录", self.open_selected)
        self._button(actions, "打开会话", lambda: self._open_replay(None))
        layout.addLayout(actions)

    @staticmethod
    def _button(layout, label, action):
        button = QPushButton(label)
        button.clicked.connect(action)
        layout.addWidget(button)
        return button

    @staticmethod
    def _menu(layout, label, actions):
        button = QToolButton()
        button.setText(label)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        for title, action in actions:
            menu.addAction(title, action)
        button.setMenu(menu)
        layout.addWidget(button)

    def _export_session(self):
        session = self.sessions_box.currentData()
        if session:
            path, _ = QFileDialog.getSaveFileName(self, "导出会话包", f"{session[:8]}.drpd-session",
                                                  "DRPD 会话包 (*.drpd-session)")
            if path:
                target = Path(path)
                if target.suffix.casefold() != ".drpd-session":
                    target = target.with_name(target.name + ".drpd-session")
                self.request.emit("session_export", str(target), (session, target))

    def _choose_session(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入会话包", "", "DRPD 会话包 (*.drpd-session)")
        if path:
            self.import_session(Path(path))

    def import_session(self, path):
        self.request.emit("session_import", None, path)

    def _backup_database(self):
        path, _ = QFileDialog.getSaveFileName(self, "备份历史日志", "drpd-history-backup.sqlite3",
                                              "SQLite (*.sqlite3)")
        if path:
            self.request.emit("storage_backup", None, Path(path))

    def _restore_database(self):
        if self._active_capture():
            self.status.setText("请先停止捕获")
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择历史数据库备份", "", "SQLite (*.sqlite3)")
        if not path:
            return
        if QMessageBox.question(self, "恢复数据库", "恢复会替换当前历史库。现有数据库将先保存为单独的备份。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self.request.emit("storage_restore", None, Path(path))

    def refresh(self):
        self._before = ""
        self.request.emit("sessions", None, self._before)

    def _older(self):
        if self._session_rows:
            self._before = self._session_rows[-1]["started"]
            self.request.emit("sessions", None, self._before)

    def search(self):
        self._page_cursors = [0]
        self._query()

    def _clear(self):
        for field in (self.keyword, self.start, self.end):
            field.clear()
        self.flagged.setChecked(False)
        for box in self._categories.values():
            box.blockSignals(True)
            box.setCurrentIndex(0)
            box.blockSignals(False)
        self.search()

    def _query(self):
        session = self.sessions_box.currentData()
        self._serial += 1
        self._current_query = self._serial
        if not session:
            self._show_rows([])
            return
        try:
            bounds = [int(item.text()) if item.text() else None for item in (self.start, self.end)]
            if any(value is not None and not 0 <= value < 2**64 for value in bounds):
                raise ValueError
            if all(value is not None for value in bounds) and bounds[0] > bounds[1]:
                raise ValueError
        except ValueError:
            self.status.setText("设备时间范围无效")
            return
        self.request.emit("query", self._current_query, (session, {
            "after": self._page_cursors[-1], "limit": 201, "start": bounds[0], "end": bounds[1],
            "text": self.keyword.text().strip(), "flagged": self.flagged.isChecked(),
            **{field: box.currentData() for field, box in self._categories.items()},
        }))

    def _previous(self):
        if len(self._page_cursors) > 1:
            self._page_cursors.pop()
            self._query()

    def _next(self):
        if self._rows:
            self._page_cursors.append(self._rows[-1]["frame"])
            self._query()

    def _delete(self):
        session = self.sessions_box.currentData()
        if not session:
            return
        if self._active_capture():
            self.status.setText("请先停止捕获")
            return
        if QMessageBox.question(self, "删除历史会话", "删除此会话的本地历史、采样与标注？",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self.request.emit("remove", None, session)

    def open_selected(self):
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            self._open_replay(self._rows[row]["frame"])

    def _open_replay(self, frame):
        session = self.sessions_box.currentData()
        if session:
            try:
                path = self._replay_path(session)
            except OSError as exc:
                self.status.setText(str(exc))
            else:
                self.request.emit("replay", frame, (session, path))

    def result(self, action, token, payload, error):
        if action not in ("sessions", "query", "remove", "replay", "session_import", "session_export",
                          "storage_check", "storage_backup", "storage_restore"):
            return
        if action == "query" and token != self._current_query:
            return
        if error:
            self.status.setText(error)
        elif action == "sessions":
            self._session_rows, storage = payload
            current = self.sessions_box.currentData()
            self.sessions_box.blockSignals(True)
            self.sessions_box.clear()
            for row in self._session_rows:
                started = datetime.fromisoformat(row["started"]).astimezone()
                self.sessions_box.addItem(f"{started:%Y-%m-%d %H:%M:%S} · {row['id'][:8]}", row["id"])
            if self._imported is not None:
                current, started = self._imported
                if self.sessions_box.findData(current) < 0:
                    local = datetime.fromisoformat(started).astimezone()
                    self.sessions_box.addItem(f"{local:%Y-%m-%d %H:%M:%S} · {current[:8]}", current)
                self._imported = None
            if (selected := self.sessions_box.findData(current)) >= 0:
                self.sessions_box.setCurrentIndex(selected)
            self.sessions_box.blockSignals(False)
            self.older.setEnabled(len(self._session_rows) == 100)
            self.status.setText(self._storage_text(storage))
            self.search()
        elif action == "query":
            self._show_rows(payload)
        elif action == "remove":
            self.refresh()
        elif action == "session_import":
            self._imported = (payload["session_id"], payload["started_at"])
            self.refresh()
        elif action == "session_export":
            self.status.setText(f"已导出 {payload['counts']['records']} 帧 · {Path(token).name}")
        elif action == "storage_check":
            self.status.setText("完整性检查通过 · " + self._storage_text(payload))
        elif action == "storage_backup":
            self.status.setText(f"已备份到 {payload.name}")
        elif action == "storage_restore":
            self.refresh()

    @staticmethod
    def _storage_text(storage):
        mib = 1024 * 1024
        space = f"历史库 {storage['database'] / mib:.2f} MiB · WAL {storage['wal'] / mib:.2f} MiB"
        return space + (f" · 磁盘剩余 {storage['free'] / mib:.0f} MiB" if storage["free"] < 256 * mib else "")

    def _show_rows(self, rows):
        has_next = len(rows) > 200
        rows = self._rows = rows[:200]
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            note = ("★ " if row["flagged"] else "") + (row["note"] or "")
            values = (row["frame"], int(row["timestamp"]), row["sender"], row["receiver"], row["sop"],
                      row["message"], row["crc"], row["event_type"], note)
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(str(value)))
        self.previous.setEnabled(len(self._page_cursors) > 1)
        self.next.setEnabled(has_next)
