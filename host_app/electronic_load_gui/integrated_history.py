from concurrent.futures import Future
from pathlib import Path
from threading import Event, Thread

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from .services.integrated_session_package import IntegratedSessionPackage
from .services.integrated_test_store import IntegratedTestStore


class IntegratedHistory(QWidget):
    """Browse and exchange sessions with one cancellable background operation at a time."""

    open_session = Signal(object)
    work_finished = Signal()
    view_ready = Signal(object, object)

    def __init__(self, path: Path, parent=None) -> None:
        super().__init__(parent)
        self.database = path
        self._future = None
        self._cancel = None
        self._callback = None
        self._closing = False
        self._available = True
        self._timer = QTimer(self, interval=50)
        self._timer.timeout.connect(self._complete)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        actions = QHBoxLayout()
        self.reload_button = QPushButton("刷新历史")
        self.open_button = QPushButton("打开回放")
        self.import_button = QPushButton("导入会话")
        self.export_button = QPushButton("导出会话")
        self.cancel_button = QPushButton("取消操作")
        self.message = QLabel()
        for button in (self.reload_button, self.open_button, self.import_button, self.export_button, self.cancel_button):
            actions.addWidget(button)
        actions.addWidget(self.message, 1)
        layout.addLayout(actions)
        self.table = QTreeWidget()
        self.table.setAccessibleName("综合测试会话历史")
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setHeaderLabels(("会话", "起始 UTC", "时长", "状态", "记录"))
        self.table.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(160)
        self.table.setMinimumHeight(112)
        layout.addWidget(self.table)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.table.currentItemChanged.connect(self._selection_changed)
        self.table.itemDoubleClicked.connect(self._open)
        self.reload_button.clicked.connect(self.refresh)
        self.open_button.clicked.connect(self._open)
        self.import_button.clicked.connect(self._import)
        self.export_button.clicked.connect(self._export)
        self.cancel_button.clicked.connect(self.cancel)
        self._selection_changed()

    @property
    def busy(self) -> bool:
        return self._future is not None

    def set_available(self, available: bool) -> None:
        self._available = available
        self._update_actions()

    def shutdown(self) -> None:
        self._closing = True
        self.cancel()

    @Slot()
    def cancel(self) -> None:
        if self._cancel is not None:
            self._cancel.set()

    def _run(self, operation, callback) -> bool:
        if self.busy or not self._available or self._closing:
            return False
        future = Future()
        cancel = Event()
        self._future, self._cancel, self._callback = future, cancel, callback

        def run():
            try:
                with IntegratedTestStore(self.database) as store:
                    result = operation(store, cancel.is_set)
                future.set_result(result)
            except Exception as exc:
                future.set_exception(exc)

        Thread(target=run, name="integrated-history").start()
        self._timer.start()
        self._update_actions()
        return True

    @Slot()
    def _complete(self) -> None:
        if self._future is None or not self._future.done():
            return
        timer_future, callback = self._future, self._callback
        self._future, self._cancel, self._callback = None, None, None
        self._timer.stop()
        if not self._closing:
            try:
                callback(timer_future.result())
            except Exception as exc:
                self.message.setText(str(exc))
        self._update_actions()
        self.work_finished.emit()

    def _selected(self):
        item = self.table.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def _update_actions(self) -> None:
        selected = self._selected()
        available = self._available and not self.busy and not self._closing
        self.reload_button.setEnabled(available)
        self.import_button.setEnabled(available)
        self.open_button.setEnabled(available and selected is not None)
        self.export_button.setEnabled(available and selected is not None and selected["status"] == "FINALIZED")
        self.cancel_button.setEnabled(self.busy)

    def _selection_changed(self, *_):
        row = self._selected()
        if row is not None:
            devices = row["metadata"]["devices"]
            identities = "  ·  ".join(f"{info.get('identity', '')} ({info.get('port', '')})" for info in devices.values())
            self.detail.setText("  ·  ".join(filter(None, (identities, row["reason"]))))
        else:
            self.detail.clear()
        self._update_actions()

    @Slot()
    def refresh(self) -> None:
        def list_sessions(store, _cancelled):
            store.recover_if_idle()
            return store.sessions()

        self._run(list_sessions, self._show_sessions)

    def _show_sessions(self, rows) -> None:
        previous = self._selected()
        self.table.clear()
        for row in rows:
            status = {"FINALIZED": "完成", "FAILED": "异常"}.get(row["status"], "记录中")
            item = QTreeWidgetItem((row["name"], row["started_at"], f"{row['duration_ns'] / 1e9:.1f} 秒",
                                    status, str(row["written"])))
            item.setData(0, Qt.ItemDataRole.UserRole, row)
            self.table.addTopLevelItem(item)
            if previous is not None and previous["id"] == row["id"]:
                self.table.setCurrentItem(item)
        if self.table.topLevelItemCount() and self.table.currentItem() is None:
            self.table.setCurrentItem(self.table.topLevelItem(0))

    def _open(self, *_):
        row = self._selected()
        if row is not None and self.open_button.isEnabled():
            self.open_session.emit(row)

    def load_view(self, request) -> bool:
        return self._run(lambda store, _cancelled: store.view(*request),
                         lambda view: self.view_ready.emit(request, view))

    @Slot()
    def _import(self) -> None:
        filename, _ = QFileDialog.getOpenFileName(self, "导入综合测试会话", "", "综合测试会话 (*.itest-session)")
        if not filename:
            return

        def done(result):
            self.message.setText("导入完成" if result[1] else "相同会话已存在")
            self.refresh()

        if self._run(lambda store, cancelled: IntegratedSessionPackage().restore(store, Path(filename), cancelled), done):
            self.message.setText("正在校验并导入…")

    @Slot()
    def _export(self) -> None:
        row = self._selected()
        if row is None:
            return
        filename, _ = QFileDialog.getSaveFileName(self, "导出综合测试会话", f"{row['id']}.itest-session",
                                                 "综合测试会话 (*.itest-session)")
        if not filename:
            return
        path = Path(filename)
        if path.suffix.casefold() != ".itest-session":
            path = path.with_name(path.name + ".itest-session")
        if self._run(lambda store, cancelled: IntegratedSessionPackage().export(store, row["id"], path, cancelled),
                     lambda _result: self.message.setText(f"已导出到 {path}")):
            self.message.setText("正在导出…")
