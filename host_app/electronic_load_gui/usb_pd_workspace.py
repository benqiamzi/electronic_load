import logging
import os
from enum import IntEnum
from pathlib import Path
from tempfile import mkstemp

from PySide6.QtCore import QModelIndex, QRegularExpression, QSettings, QSignalBlocker, QStandardPaths, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QAction, QActionGroup, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMenu, QMessageBox, QProgressBar, QPushButton, QSplitter, QStackedWidget,
    QTableView, QToolButton, QVBoxLayout, QWidget,
)

from .history_views import HistoryPage
from .inquiry_views import SourceInquiryMenu
from .pd_views import CaptureFilter, CaptureTableModel, CRC_TEXT, PacketDetails, STATUS_TEXT
from .services.capture_service import DeviceState
from .services.device_service import DeviceService
from .services.export_service import ExportJob
from .services.inquiry_readback import decode_readback
from .services.log_service import Annotation
from .services.replay_service import ReplayService, ReplayState
from .services.telemetry_service import TelemetryState
from .telemetry_views import MeasurementPage
from .sink_views import SinkPdoDialog
from .theme import PLACEHOLDER, set_tone
from .timestrip import Timestrip


class PdPage(IntEnum):
    DEVICE = 0
    OVERVIEW = 1
    ANALYSIS = 2
    POWER = 3
    VDM = 4
    EXTENDED = 5
    DIAGNOSTICS = 6
    REPLAY = 7
    MEASUREMENT = 8
    TIMESTRIP = 9
    HISTORY = 10


_DETAIL_TABS = {PdPage.ANALYSIS: 0, PdPage.POWER: 2, PdPage.VDM: 3, PdPage.EXTENDED: 4, PdPage.DIAGNOSTICS: 5}
_REPLAY_TEXT = {"idle": "尚未打开文件", "ready": "就绪", "playing": "回放中", "paused": "已暂停",
                "ended": "回放完成", "error": "文件错误"}
_CONNECTION_TEXT = {"disconnected": "未连接", "connecting": "正在连接", "connected": "已连接",
                    "disconnecting": "正在断开", "error": "连接异常"}
_CAPTURE_TEXT = {"idle": "未采集", "starting": "正在启动", "running": "采集中", "stopping": "正在停止",
                 "draining": "正在读完设备队列"}


def _label(text="", role="caption") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setProperty("role", role)
    return label


def _button(text, callback, *, primary=False) -> QPushButton:
    button = QPushButton(text)
    if primary:
        button.setProperty("variant", "primary")
    button.clicked.connect(callback)
    return button


def _action(parent, text, callback) -> QAction:
    action = QAction(text, parent)
    action.triggered.connect(lambda _checked: callback())
    return action


def _combo(items, name) -> QComboBox:
    combo = QComboBox()
    combo.setAccessibleName(name)
    for title, key in items:
        combo.addItem(title, key)
    return combo


class UsbPdWorkspace(QWidget):
    status_changed = Signal(str)
    notice = Signal(str)
    closed = Signal()
    _load_file = Signal(object)
    _replay_control = Signal(str, float)
    _file_ack = Signal(int)
    _export_file = Signal(object)
    _close_file = Signal()
    _history_request = Signal(object, str, object, object)
    _seek_frame = Signal(object)

    def __init__(self, settings, port_reserved, parent=None, *, device_factory=None) -> None:
        super().__init__(parent)
        self.setObjectName("pdWorkspace")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.settings = settings
        if settings.format() == QSettings.Format.IniFormat:
            history_dir = Path(settings.fileName()).absolute().parent
        else:
            history_dir = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation))
        self._log_path = history_dir / "drpd-history.sqlite3"
        self._history_files = set()
        self._history_frame = None
        self._history_restoring = False
        self._replay_generation = 0
        self._annotation_generation = 0
        self._stream_path = ""
        self._port_reserved = port_reserved
        factory = {"device_factory": device_factory} if device_factory else {}
        self.device = DeviceService(self, log_path=self._log_path, **factory)
        self._telemetry = TelemetryState()
        self.live_model = CaptureTableModel(self)
        self.replay_model = CaptureTableModel(self)
        self._dataset = "live"
        self._page_actions = {}
        self._page_menus = {}
        self._mode_actions = {}
        self._sink_requesting = False
        self.source_menu = SourceInquiryMenu(self.device, self)
        self.current_page = PdPage.OVERVIEW
        self._selected = {"live": None, "replay": None}
        self._file_thread = None
        self._file_worker = None
        self._replay = ReplayState()
        self._exporting = False
        self._waiting_export = None
        self._archive_pending = False
        self._saved_live_count = 0
        self._closing = False
        self._closed = False
        self._follow = self.settings.value("pd/auto_follow", True, type=bool)
        self._filter_timer = QTimer(self, singleShot=True, interval=100)
        self._filter_timer.timeout.connect(self._apply_filter)
        self._build()
        self.device.changed.connect(self._device_changed)
        self.device.telemetry_changed.connect(self._telemetry_changed)
        self.device.sink_capabilities_changed.connect(self._sink_changed)
        self.device.source_inquiry_changed.connect(self._source_inquiry_result)
        self.device.session_sample.connect(self.timestrip.add_sample)
        self.device.history_error.connect(self._notice)
        self.device.stream_changed.connect(self._stream_changed)
        self.device.batch_ready.connect(self._live_batch)
        self.device.error.connect(self._notice)
        self.device.snapshot_ready.connect(self._snapshot_ready)
        self.device.capture_cleared.connect(self._live_cleared)
        self.device.finished.connect(self._maybe_closed)
        self.refresh_ports()
        self._port_scan = QTimer(self, interval=1500)
        self._port_scan.timeout.connect(self._scan_ports)
        self._port_scan.start()
        self._device_changed(self.device.state)
        self._replay_changed(self._replay)
        try:
            page = PdPage(int(self.settings.value("pd/page", int(PdPage.OVERVIEW))))
        except (TypeError, ValueError):
            page = PdPage.OVERVIEW
        self.show_page(page)

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 10, 16, 12)
        self.pages = QStackedWidget()
        self.device_page = self._build_device_page()
        self.pages.addWidget(self.device_page)
        self.dashboard = QSplitter(Qt.Orientation.Vertical)
        self.dashboard.setChildrenCollapsible(False)
        self.measurements = MeasurementPage(self.device, self.settings)
        self.message_panel = self._build_analyzer()
        self.dashboard.addWidget(self.measurements)
        self.dashboard.addWidget(self.message_panel)
        self.dashboard.setStretchFactor(0, 3)
        self.dashboard.setStretchFactor(1, 2)
        self.dashboard.splitterMoved.connect(self._save_dashboard_layout)
        self.pages.addWidget(self.dashboard)
        self.history = HistoryPage(lambda: self.device.state.capture != "idle", self._history_replay_path)
        self.history.request.connect(self._request_history)
        self.pages.addWidget(self.history)
        self.pdo_dialog = SinkPdoDialog(self.device, self)
        outer.addWidget(self.pages, 1)

    def add_toolbar_actions(self, toolbar, before):
        page_group = QActionGroup(self)
        actions = []

        def page_action(page, label):
            action = QAction(label, page_group)
            action.setCheckable(True)
            action.triggered.connect(lambda: self.show_page(page))
            self._page_actions[page] = action
            return action

        def menu_button(label, entries=()):
            menu = QMenu(self)
            button = QToolButton()
            button.setText(label)
            button.setMenu(menu)
            button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            for page, title in entries:
                menu.addAction(page_action(page, title))
                self._page_menus[page] = button
            actions.append(toolbar.insertWidget(before, button))
            return menu

        overview = page_action(PdPage.OVERVIEW, "总览")
        toolbar.insertAction(before, overview)
        actions.append(overview)
        menu_button("设备", ((PdPage.DEVICE, "设备连接"),))
        mode = menu_button("模式")
        self._mode_button = toolbar.widgetForAction(actions[-1])
        self._mode_button.setAccessibleName("DRPD 模式")
        for target in ("SINK", "OBSERVER"):
            action = _action(mode, target, lambda role=target: self._confirm_bus_role(role))
            action.setCheckable(True)
            mode.addAction(action)
            self._mode_actions[target] = action
        mode.addSeparator()
        self.pdo_action = _action(mode, "PDO选择", self.pdo_dialog.open)
        mode.addAction(self.pdo_action)
        mode.addMenu(self.source_menu)
        self._sync_mode(self.device.state)
        capture = menu_button("捕获")
        capture.addActions((self.go, self.halt, self.query, self.stream_button))
        capture.addSeparator()
        capture.addActions((self.clear_display, self.clear_raw, self.live_export))
        menu_button("分析", (
            (PdPage.ANALYSIS, "协议分析"), (PdPage.POWER, "PDO/RDO"), (PdPage.VDM, "VDM/VDO"),
            (PdPage.EXTENDED, "Extended/EPR"), (PdPage.DIAGNOSTICS, "诊断"), (PdPage.TIMESTRIP, "Timestrip"),
        ))
        files = menu_button("文件", ((PdPage.REPLAY, "离线回放"), (PdPage.HISTORY, "历史日志")))
        files.insertAction(files.actions()[0], _action(files, "打开捕获…", self._choose_file))
        menu_button("仪表", ((PdPage.MEASUREMENT, "电量与波形"),))
        toolbar.insertAction(before, self.capture_toggle)
        toolbar.widgetForAction(self.capture_toggle).setProperty("pdCapture", True)
        actions.append(self.capture_toggle)
        self._sync_toolbar_page()
        return tuple(actions)

    def _sync_toolbar_page(self):
        if action := self._page_actions.get(self.current_page):
            action.setChecked(True)
        for button in set(self._page_menus.values()):
            active = button is self._page_menus.get(self.current_page)
            if button.property("pdActive") != active:
                button.setProperty("pdActive", active)
                button.style().unpolish(button)
                button.style().polish(button)

    def _build_device_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        panel = QFrame()
        panel.setProperty("role", "panel")
        body = QVBoxLayout(panel)
        body.setContentsMargins(16, 14, 16, 16)
        body.addWidget(_label("DRPD 设备连接", "heading"))
        row = QHBoxLayout()
        serial = _label("串口")
        self.port_combo = _combo((), "DRPD 串口")
        self.port_combo.setMinimumWidth(220)
        serial.setBuddy(self.port_combo)
        self.refresh = _button("刷新串口", self.refresh_ports)
        self.connect_button = _button("连接", self._toggle_connection, primary=True)
        self.status_button = _button("读取设备状态", self.device.refresh_status.emit)
        for widget in (serial, self.port_combo, self.refresh, self.connect_button, self.status_button):
            row.addWidget(widget)
        row.addStretch()
        body.addLayout(row)
        form = QFormLayout()
        form.setHorizontalSpacing(20)
        self.device_labels = {}
        for key, title in (("connection", "连接状态"), ("identity", "设备标识"), ("firmware", "固件版本"),
                           ("role", "CC 角色"), ("attach", "Attach 状态"),
                           ("queue", "设备捕获队列"), ("sink_error", "Sink 错误码"),
                           ("sink_state", "DUT 协商状态"), ("device_capture", "设备捕获开关"), ("cycle", "捕获周期"),
                           ("epr_config", "固件 EPR 配置"), ("firmware_epr_count", "固件 EPR PDO 数"),
                           ("last", "最近通信"), ("error", "最近错误")):
            label = _label(PLACEHOLDER, "summary")
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            label.setWordWrap(True)
            self.device_labels[key] = label
            form.addRow(_label(title), label)
        body.addLayout(form)
        layout.addWidget(panel)
        layout.addStretch()
        return page

    def _build_analyzer(self) -> QWidget:
        panel = QFrame()
        panel.setProperty("role", "panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(7)
        self.go = _action(self, "开始捕获", self._start_capture)
        self.halt = _action(self, "停止捕获", self.device.stop_capture.emit)
        self.query = _action(self, "读取源能力", lambda: self.source_menu.send("GET_SOURCE_CAP"))
        self.clear_display = _action(self, "清空显示", self._hide_rows)
        self.clear_raw = _action(self, "清空本次捕获", self._clear_capture)
        self.stream_button = _action(self, "实时 CSV…", self._toggle_stream)
        self.capture_toggle = _action(self, "开始捕获", self._toggle_capture)
        self.live_export = self._export_menu("live").menuAction()

        self.replay_controls = QWidget()
        row = QHBoxLayout(self.replay_controls)
        row.setContentsMargins(0, 0, 0, 0)
        self.open_button = _button("打开捕获…", self._choose_file, primary=True)
        self.play = _button("继续", lambda: self._replay_control.emit("play", 0.0))
        self.pause = _button("暂停", lambda: self._replay_control.emit("pause", 0.0))
        self.stop_replay = _button("停止", lambda: self._replay_control.emit("stop", 0.0))
        self.step = _button("单帧", lambda: self._replay_control.emit("step", 0.0))
        self.speed = _combo([(f"{speed:g}×", speed) for speed in (0.25, 0.5, 1.0, 2.0, 5.0, 20.0, 100.0)], "回放速度")
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(lambda: self._replay_control.emit("speed", self.speed.currentData()))
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setFormat("%p%")
        self.progress.setAccessibleName("回放进度")
        for button in (self.open_button, self.play, self.pause, self.stop_replay, self.step, self.speed, self.progress):
            row.addWidget(button)
        row.addStretch()
        self.replay_export = QToolButton()
        self.replay_export.setText("保存 / 导出")
        self.replay_export.setMenu(self._export_menu("replay"))
        self.replay_export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        row.addWidget(self.replay_export)
        layout.addWidget(self.replay_controls)

        heading = QHBoxLayout()
        self.message_title = _label("捕获消息", "heading")
        heading.addWidget(self.message_title)
        self.capture_summary = _label()
        self.capture_summary.setWordWrap(True)
        heading.addWidget(self.capture_summary, 1)
        self._add_analyzer_tools(heading)
        layout.addLayout(heading)
        self.filter_panel = QWidget()
        self.filter_panel.setLayout(self._build_filters())
        layout.addWidget(self.filter_panel)
        self.filter = CaptureFilter(self)
        self.filter.setSourceModel(self.live_model)
        self.table = QTableView()
        self.table.setObjectName("pdCaptureTable")
        self.table.setAccessibleName("PD 报文列表")
        self.table.setModel(self.filter)
        self.table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        for column, width in enumerate((55, 126, 73, 69, 52, 168, 36, 64, 92, 62)):
            self.table.setColumnWidth(column, width)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.selectionModel().currentChanged.connect(self._current_changed)
        self.table.doubleClicked.connect(self._open_message_details)
        self.details = PacketDetails()
        split = QSplitter(Qt.Orientation.Vertical)
        self.analyzer_split = split
        self.timestrip = Timestrip()
        self.timestrip.selected.connect(self._select_timeline_frame)
        self.timestrip.range_selected.connect(self._filter_timeline_range)
        self.timestrip.samples_requested.connect(self._timeline_samples)
        self.timestrip.sample_bounds_requested.connect(self._timeline_sample_bounds)
        split.setChildrenCollapsible(False)
        split.addWidget(self.table)
        split.addWidget(self.details)
        split.addWidget(self.timestrip)
        split.setSizes([340, 260])
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.splitterMoved.connect(self._save_analyzer_layout)
        layout.addWidget(split, 1)
        self.replay_controls.hide()
        self.timestrip.hide()
        return panel

    def _build_filters(self) -> QVBoxLayout:
        first, second, third = QHBoxLayout(), QHBoxLayout(), QHBoxLayout()
        self.sop_filter = _combo([("全部 SOP", ""), *( (name, name) for name in ("SOP", "SOP'", "SOP''", "Hard Reset", "Cable Reset") )], "SOP 过滤")
        self.type_filter = QLineEdit(placeholderText="消息类型")
        self.type_filter.setAccessibleName("消息类型过滤")
        self.crc_filter = _combo([("全部 CRC", ""), *((v, k) for k, v in CRC_TEXT.items())], "CRC 过滤")
        self.state_filter = _combo([("全部状态", ""), *((v, k) for k, v in STATUS_TEXT.items())], "解析状态过滤")
        self.scope_filter = _combo([("全部协议", ""), ("PDO/RDO", "power"), ("VDM/VDO", "vdm"), ("Extended", "extended")], "协议分类过滤")
        self.level_filter = _combo([("全部诊断级别", ""), ("错误", "error"), ("提示", "warning")], "诊断级别过滤")
        roles = [(name, name) for name in ("Source", "Sink", "Cable", "Port")]
        self.sender_filter = _combo([("全部发送端", ""), *roles], "发送端过滤")
        self.receiver_filter = _combo([("全部接收端", ""), *roles], "接收端过滤")
        events = [(name, name) for name in ("Attach", "Detach", "Hard Reset", "Cable Reset", "Protocol Error",
                                            "Sync Trigger", "OVP", "OCP", "Sink Error", "Sink Warning", "Firmware Event")]
        events.append(("源端查询回读", "Source Inquiry"))
        self.event_filter = _combo([("全部事件", ""), *events], "事件过滤")
        self.flag_filter = _combo([("全部标注", False), ("仅已标记", True)], "标记过滤")
        self.keyword = QLineEdit(placeholderText="搜索消息、SVID、原始字或诊断代码")
        self.keyword.setAccessibleName("搜索 PD 报文")
        self.keyword.returnPressed.connect(self._find_first)
        self.time_from = QLineEdit(placeholderText="起始 µs")
        self.time_to = QLineEdit(placeholderText="结束 µs")
        for field, name in ((self.time_from, "起始时间"), (self.time_to, "结束时间")):
            field.setAccessibleName(name)
            field.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,20}"), field))
            field.setMaximumWidth(134)
        self._filter_widgets = (self.sop_filter, self.type_filter, self.crc_filter, self.state_filter,
                                self.scope_filter, self.level_filter, self.keyword, self.time_from, self.time_to,
                                self.sender_filter, self.receiver_filter, self.event_filter, self.flag_filter)
        for widget in self._filter_widgets[:6]:
            first.addWidget(widget, 1 if widget is self.type_filter else 0)
        for widget in self._filter_widgets[6:9]:
            second.addWidget(widget, 1 if widget is self.keyword else 0)
        for widget in self._filter_widgets[9:]:
            third.addWidget(widget)
        for widget in self._filter_widgets:
            signal = widget.textChanged if isinstance(widget, QLineEdit) else widget.currentIndexChanged
            signal.connect(lambda *_: self._filter_timer.start())
        second.addWidget(_button("定位", self._find_first))
        second.addWidget(_button("清除过滤", self._clear_filters))
        third.addStretch()
        filters = QVBoxLayout()
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setSpacing(5)
        filters.addLayout(first)
        filters.addLayout(second)
        filters.addLayout(third)
        return filters

    def _add_analyzer_tools(self, heading):
        self.flag_button = _button("标记", self._flag_record)
        self.note_button = _button("备注…", self._note_record)
        self.flag_button.setEnabled(False)
        self.note_button.setEnabled(False)
        heading.addWidget(self.flag_button)
        heading.addWidget(self.note_button)
        self.layout_button = QToolButton()
        self.layout_button.setText("布局")
        self.layout_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.layout_button)
        self._filter_action = menu.addAction("显示筛选区")
        self._filter_action.setCheckable(True)
        self._filter_action.toggled.connect(self._show_analyzer_filters)
        menu.addSeparator()
        self._list_action = self._pane_action(menu, "显示报文列表", "list")
        self._detail_action = self._pane_action(menu, "显示报文详情", "details")
        self._timeline_action = self._pane_action(menu, "显示 Timestrip", "timeline")
        menu.addAction("恢复默认", self._reset_analyzer_layout)
        self.layout_button.setMenu(menu)
        heading.addWidget(self.layout_button)

    def _pane_action(self, menu, label, key):
        action = menu.addAction(label)
        action.setCheckable(True)
        action.setChecked(self.settings.value(f"pd/layout-v1/{key}", True, type=bool))
        action.toggled.connect(lambda visible: self._show_analyzer_pane(key, visible))
        return action

    def _export_menu(self, dataset: str) -> QMenu:
        menu = QMenu("保存 / 导出", self)
        for label, kind in (("原始捕获…", "raw"), ("CSV 摘要…", "csv"), ("JSON 详情…", "json"), ("诊断报告…", "diagnostics")):
            action = menu.addAction(label)
            action.triggered.connect(lambda checked=False, value=kind: self._choose_export(dataset, value))
        return menu

    def show_page(self, page: PdPage) -> None:
        self.current_page = page
        self.settings.setValue("pd/page", int(page))
        self._sync_toolbar_page()
        widget = {PdPage.DEVICE: self.device_page, PdPage.HISTORY: self.history}.get(page, self.dashboard)
        self.pages.setCurrentWidget(widget)
        if page == PdPage.HISTORY:
            self.history.refresh()
        if widget is not self.dashboard:
            return
        overview = page == PdPage.OVERVIEW
        measurement = page == PdPage.MEASUREMENT
        self.measurements.setVisible(overview or measurement)
        self.message_panel.setVisible(not measurement)
        if overview or measurement:
            self.measurements.set_compact(overview)
        if measurement:
            return
        self._restore_analyzer_filters()
        self.timestrip.setVisible(page == PdPage.TIMESTRIP and self._timeline_action.isChecked())
        self.table.setVisible(overview or self._list_action.isChecked())
        self.details.setVisible(not overview and self._detail_action.isChecked())
        if overview:
            self._show_dataset("live")
            default = [360, 235]
            saved = self.settings.value("pd/layout-v2/overview-split", default, type=list)
            if len(saved) == 2 and all(str(value).isdigit() for value in saved):
                self.dashboard.setSizes([int(value) for value in saved])
            else:
                self.dashboard.setSizes(default)
        else:
            self._restore_analyzer_layout()
        if page == PdPage.REPLAY:
            self._show_dataset("replay")
        if page in _DETAIL_TABS:
            self.details.setCurrentIndex(_DETAIL_TABS[page])
        self._apply_filter()
        if page == PdPage.TIMESTRIP:
            self._refresh_timeline()

    def _save_dashboard_layout(self):
        if self.current_page == PdPage.OVERVIEW:
            self.settings.setValue("pd/layout-v2/overview-split", self.dashboard.sizes())

    def _layout_key(self):
        return "pd/layout-v1/" + ("timestrip-split" if self.current_page == PdPage.TIMESTRIP else "message-split")

    def _save_analyzer_layout(self, *_):
        self.settings.setValue(self._layout_key(), self.analyzer_split.sizes())

    def _restore_analyzer_layout(self):
        default = [190, 130, 280] if self.current_page == PdPage.TIMESTRIP else [340, 260, 0]
        saved = self.settings.value(self._layout_key(), default, type=list)
        if len(saved) == 3 and all(str(value).isdigit() for value in saved):
            self.analyzer_split.setSizes([int(value) for value in saved])
        else:
            self.analyzer_split.setSizes(default)

    def _show_analyzer_pane(self, key, visible):
        self.settings.setValue(f"pd/layout-v1/{key}", visible)
        if key == "timeline":
            self.timestrip.setVisible(visible and self.current_page == PdPage.TIMESTRIP)
            if visible:
                self._refresh_timeline()
        elif self.current_page != PdPage.OVERVIEW:
            {"list": self.table, "details": self.details}[key].setVisible(visible)

    def _filter_layout_key(self):
        return "pd/layout-v2/overview-filters" if self.current_page == PdPage.OVERVIEW else "pd/layout-v1/filters"

    def _show_analyzer_filters(self, visible):
        self.settings.setValue(self._filter_layout_key(), visible)
        self.filter_panel.setVisible(visible)

    def _restore_analyzer_filters(self):
        visible = self.settings.value(self._filter_layout_key(), self.current_page != PdPage.OVERVIEW, type=bool)
        with QSignalBlocker(self._filter_action):
            self._filter_action.setChecked(visible)
        self.filter_panel.setVisible(visible)

    def _reset_analyzer_layout(self):
        for key in ("timestrip-split", "message-split"):
            self.settings.remove("pd/layout-v1/" + key)
        for key, action in (("list", self._list_action), ("details", self._detail_action), ("timeline", self._timeline_action)):
            action.setChecked(True)
            self.settings.remove(f"pd/layout-v1/{key}")
        self.settings.remove(self._filter_layout_key())
        self._restore_analyzer_filters()
        self._restore_analyzer_layout()

    def _show_dataset(self, dataset: str) -> None:
        if self._dataset != dataset:
            self._dataset = dataset
            self.filter.setSourceModel(self.live_model if dataset == "live" else self.replay_model)
            self._restore_selection(self._selected[dataset])
        self.message_title.setText("捕获消息" if dataset == "live" else "回放消息")
        self.replay_controls.setVisible(dataset == "replay")
        self._update_summary()

    def _restore_selection(self, frame_index) -> None:
        if frame_index is not None:
            model = self.filter.sourceModel()
            for row, event in enumerate(model.rows):
                if event.index == frame_index:
                    proxy = self.filter.mapFromSource(model.index(row, 0))
                    if proxy.isValid():
                        self.table.setCurrentIndex(proxy)
                        return
                    break
        self.details.set_event(None)

    @Slot(QModelIndex, QModelIndex)
    def _current_changed(self, current, previous) -> None:
        event = current.data(CaptureTableModel.EventRole)
        if event is not None:
            self._selected[self._dataset] = event.index
        self.details.set_event(event)
        self._update_annotation_buttons(event)
        self._refresh_timeline()

    def _open_message_details(self, index):
        if self.current_page == PdPage.OVERVIEW:
            self.table.setCurrentIndex(index)
            self.show_page(PdPage.ANALYSIS)

    def _start_capture(self):
        self.show_page(PdPage.OVERVIEW)
        self.device.start_capture.emit()

    def _toggle_capture(self):
        if self.halt.isEnabled():
            self.halt.trigger()
        else:
            self.go.trigger()

    def _update_annotation_buttons(self, event):
        annotatable = event is not None and len(event.session_id) == 32
        self.flag_button.setEnabled(annotatable)
        self.note_button.setEnabled(annotatable)
        if annotatable:
            self.flag_button.setText("取消标记" if self.filter.sourceModel().annotation(event).flagged else "标记")

    def _apply_filter(self) -> None:
        self.filter.configure(sop=self.sop_filter.currentData(), message=self.type_filter.text().strip().casefold(),
                              crc=self.crc_filter.currentData(), state=self.state_filter.currentData(),
                              scope=self.scope_filter.currentData(), level=self.level_filter.currentData(),
                              start=int(self.time_from.text()) if self.time_from.text() else None,
                              end=int(self.time_to.text()) if self.time_to.text() else None,
                              sender=self.sender_filter.currentData(), receiver=self.receiver_filter.currentData(),
                              event_type=self.event_filter.currentData(), flagged=self.flag_filter.currentData(),
                              keyword=self.keyword.text().strip().casefold(),
                              diagnostics_only=self.current_page == PdPage.DIAGNOSTICS)
        self._update_summary()

    def _find_first(self) -> None:
        self._apply_filter()
        if self.filter.rowCount():
            index = self.filter.index(0, 0)
            self.table.setCurrentIndex(index)
            self.table.scrollTo(index)

    def _clear_filters(self) -> None:
        for widget in self._filter_widgets:
            if isinstance(widget, QLineEdit):
                widget.clear()
            else:
                widget.setCurrentIndex(0)
        self._apply_filter()

    def focus_search(self) -> None:
        if self.pages.currentWidget() is not self.dashboard or self.current_page == PdPage.MEASUREMENT:
            self.show_page(PdPage.OVERVIEW)
        self._filter_action.setChecked(True)
        self.keyword.setFocus()
        self.keyword.selectAll()

    def set_auto_follow(self, enabled: bool) -> None:
        self._follow = enabled
        self.settings.setValue("pd/auto_follow", enabled)

    @Slot()
    def _scan_ports(self) -> None:
        if self.isVisible() and self.current_page == PdPage.DEVICE and self.device.state.connection in ("disconnected", "error"):
            self.refresh_ports()

    @Slot()
    def refresh_ports(self) -> None:
        ports = self.device.available_ports() or [(None, "未发现串口")]
        current = [(self.port_combo.itemData(i), self.port_combo.itemText(i)) for i in range(self.port_combo.count())]
        if ports == current:
            return
        previous = self.port_combo.currentData() or self.settings.value("pd/port")
        self.port_combo.clear()
        for name, display in ports:
            self.port_combo.addItem(display, name)
        index = self.port_combo.findData(previous)
        if index >= 0:
            self.port_combo.setCurrentIndex(index)

    def _toggle_connection(self) -> None:
        if self.device.state.connection == "connected":
            self.device.disconnect_port.emit()
            return
        port = self.port_combo.currentData()
        if not port:
            self._notice("没有可连接的 DRPD 串口")
        elif self._port_reserved(port):
            self._notice(f"{port} 正由电子负载工作区使用")
        else:
            self.settings.setValue("pd/port", port)
            self.device.connect_port(port)

    @Slot(object)
    def _telemetry_changed(self, state: TelemetryState) -> None:
        self._telemetry = state
        self._device_changed(self.device.state)

    def _sync_mode(self, state: DeviceState) -> None:
        if not self._mode_actions:
            return
        available = state.can_switch_role and not self._sink_requesting
        for target, action in self._mode_actions.items():
            action.setChecked(state.role == target)
            action.setEnabled(available and state.role != target)
        if state.role_changing:
            label = "模式 · 切换中"
        else:
            name = {"SINK": "受电", "OBSERVER": "旁路"}.get(state.role)
            label = f"模式 · {name}" if name else "模式"
        self._mode_button.setText(label)
        if self._sink_requesting:
            hint = "供电档位请求结束后可切换模式"
        elif state.inquiry_busy:
            hint = "源端查询结束后可切换模式"
        elif state.role_changing:
            hint = "正在读取设备角色"
        elif state.role:
            hint = f"当前模式 {state.role}"
        else:
            hint = "连接 DRPD 后可切换模式"
        self._mode_button.setToolTip(hint)

    @Slot(object)
    def _sink_changed(self, snapshot) -> None:
        if snapshot.requesting != self._sink_requesting:
            self._sink_requesting = snapshot.requesting
            self._device_changed(self.device.state)

    def _confirm_bus_role(self, target: str) -> None:
        self._sync_mode(self.device.state)
        if not self._mode_actions[target].isEnabled():
            return
        message = (
            "切换会结束 DRPD 当前的 Sink 协商，接通 DUT 和 USDS 的 VBUS，并将角色保存到设备设置。"
            "直通后由两端设备协商，VBUS 可能升到高于 5 V。请先确认两端额定值和供电限制。"
            if target == "OBSERVER" else "切换会关闭 USDS 的 VBUS 路径，由 DRPD 恢复 Sink 协商，并保存角色设置。"
        )
        if QMessageBox.question(self, f"切换到 {target}", message,
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self.device.set_bus_role.emit(target)

    @Slot(object)
    def _device_changed(self, state: DeviceState) -> None:
        connected = state.connection == "connected"
        busy = state.connection in ("connecting", "disconnecting")
        active = state.capture != "idle"
        self.connect_button.setText("断开" if connected else "连接")
        self.connect_button.setEnabled(not busy and not self._closing)
        self.refresh.setEnabled(not connected and not busy)
        self.port_combo.setEnabled(not connected and not busy)
        self.status_button.setEnabled(connected and not state.role_changing)
        self._sync_mode(state)
        self.go.setEnabled(connected and not active and not state.role_changing and not self._history_restoring
                           and state.device_capture is not True and not state.capture_recovery_pending)
        self.stream_button.setEnabled(connected)
        orphaned_capture = (connected and not active and state.device_capture is True
                            and not state.capture_recovery_pending and not state.role_changing)
        self.halt.setEnabled(state.capture in ("running", "starting") or orphaned_capture)
        if self.halt.isEnabled():
            capture_text = self.halt.text()
        elif active:
            capture_text = _CAPTURE_TEXT[state.capture]
        else:
            capture_text = self.go.text()
        self.capture_toggle.setText(capture_text)
        self.capture_toggle.setEnabled(self.go.isEnabled() or self.halt.isEnabled())
        can_inquire = state.can_inquire_source and not self._sink_requesting
        self.source_menu.set_available(can_inquire)
        self.query.setEnabled(can_inquire)
        self.clear_raw.setEnabled(not active and not self._exporting and state.count > 0)
        self.live_export.setEnabled(not self._exporting and state.count > 0)
        self.clear_display.setEnabled(self.live_model.rowCount() > 0)
        values = {"connection": f"{_CONNECTION_TEXT[state.connection]} {state.port}".strip(),
                  "identity": state.identity, "firmware": state.firmware, "sink_state": state.sink_state,
                  "role": state.role or (self._telemetry.role.role if connected and self._telemetry.role else ""),
                  "attach": self._telemetry.role.attach if connected and self._telemetry.role else state.attach,
                  "sink_error": self._telemetry.sink_error if connected else None, "queue": state.queue,
                  "device_capture": ("ON" if state.device_capture else "OFF") if state.device_capture is not None else "",
                  "cycle": f"{state.cycle_ns:g} ns" if state.cycle_ns is not None else "", "epr_config": state.epr_config,
                  "firmware_epr_count": state.firmware_epr_count, "last": state.last_communication, "error": state.error}
        for key, value in values.items():
            label = self.device_labels[key]
            label.setText(str(value) if value is not None and value != "" else PLACEHOLDER)
            if key == "error":
                set_tone(label, "error" if value else "muted")
        self._update_summary()
        status = f"USB PD  {_CONNECTION_TEXT[state.connection]}{' ' + state.port if state.port else ''}"
        if active:
            status += f" · {_CAPTURE_TEXT[state.capture]} {state.count} 帧"
        if state.waiting_for_ui:
            status += " · 背压"
        if state.error:
            status += " · 有告警"
        if self._replay.state == "playing":
            status += " · 回放中"
        self.status_changed.emit(status)

    def _update_summary(self) -> None:
        showing = self.filter.rowCount()
        if self._dataset == "live":
            state = self.device.state
            metrics = state.metrics
            self.capture_summary.setToolTip(
                f"主机读取 {metrics.received} · 分析 {metrics.analyzed} · 原始归档 {metrics.archived}\n"
                f"待交付 {metrics.pending}（峰值 {metrics.peak_pending}）· 背压 {metrics.backpressure_count} 次\n"
                f"CRC 不可用 {metrics.crc_unavailable} · 读取失败 {metrics.capture_read_errors} · "
                f"写入失败 {metrics.journal_errors}\n"
                "固件未提供物理漏捕计数"
            )
            queue = str(state.queue) if state.queue is not None else PLACEHOLDER
            epr = f"EPR {'已观察到通告' if state.epr_observed else '未观察到通告'} · 有效 PDO {state.epr_pdo_count}"
            hidden = f" · 显示窗口外 {self.live_model.hidden} 帧" if self.live_model.hidden else ""
            wait = " · 背压，设备仍在排队，丢失计数不可用" if state.waiting_for_ui else ""
            self.capture_summary.setText(f"{_CAPTURE_TEXT[state.capture]} · {state.count} 帧 · 显示 {showing} · 主机 CRC 错误 {state.crc_errors}"
                                         f" · 诊断 {state.diagnostic_count} · 设备队列 {queue}（峰值 {state.peak_queue}） · {epr}{hidden}{wait}")
        else:
            state = self._replay
            name = state.path.name if state.path else PLACEHOLDER
            metadata = state.metadata or {}
            peer = metadata.get("peer", "")
            hidden = f" · 显示窗口外 {self.replay_model.hidden} 帧" if self.replay_model.hidden else ""
            self.capture_summary.setText(f"{_REPLAY_TEXT[state.state]} · {name} · 已读 {state.count} 帧 · 显示 {showing}{hidden}"
                                         + (f" · {peer}" if peer else ""))
            self.capture_summary.setToolTip("\n".join(f"{k}: {v}" for k, v in metadata.items()))

    @Slot(object, int)
    def _live_batch(self, batch, token: int) -> None:
        try:
            if not self._closing:
                selected = self._current_event() if self._dataset == "live" else None
                self._append(self.live_model, batch, "live")
                if selected is not None and selected.record is None:
                    for event in self.live_model.rows:
                        if event.record is not None and event.inquiry is selected.inquiry:
                            self._restore_selection(event.index)
                            break
                self.clear_display.setEnabled(self.live_model.rowCount() > 0)
        finally:
            self.device.acknowledge.emit(token)

    @Slot(object)
    def _source_inquiry_result(self, result) -> None:
        if self._closing or result.busy or result.status is None or result.request is None:
            return
        self.live_model.add_inquiry(decode_readback(result))
        self.clear_display.setEnabled(self.live_model.rowCount() > 0)
        if self._dataset == "live":
            if self._follow and not self.table.currentIndex().isValid():
                self.table.scrollToBottom()
            self.details.set_event(self._current_event())
            self._update_summary()

    @Slot(object, int)
    def _replay_batch(self, batch, token: int) -> None:
        try:
            if not self._closing:
                self._append(self.replay_model, batch, "replay")
        finally:
            self._file_ack.emit(token)

    def _append(self, model, batch, dataset: str) -> None:
        model.append(batch)
        if dataset == "replay":
            self._load_annotations(dataset, batch)
        if self._dataset == dataset:
            if self._follow and not self.table.currentIndex().isValid():
                self.table.scrollToBottom()
            self._update_summary()
            if dataset == "replay" and self._history_frame is not None:
                frame, self._history_frame = self._history_frame, None
                self._select_timeline_frame(frame)
            self._refresh_timeline()

    def _load_annotations(self, dataset, events):
        ranges = {}
        for event in events:
            if len(event.session_id) == 32:
                begin, _ = ranges.get(event.session_id, (event.session_index, event.session_index))
                ranges[event.session_id] = (begin, event.session_index)
        replay_generation = self._replay_generation if dataset == "replay" else None
        for session, (begin, end) in ranges.items():
            token = (self._annotation_generation, replay_generation, dataset, session)
            self._request_history("annotations", token, (session, begin, end))

    def _refresh_history_cache(self):
        self._annotation_generation += 1
        for dataset, model in (("live", self.live_model), ("replay", self.replay_model)):
            model.clear_annotations()
            self._load_annotations(dataset, model.rows)
        self._apply_filter()
        self._update_annotation_buttons(self._current_event())
        self.timestrip.invalidate_archive()

    def _hide_rows(self) -> None:
        self.live_model.clear(display_only=True)
        self._selected["live"] = None
        self.clear_display.setEnabled(False)
        if self._dataset == "live":
            self.details.set_event(None)
        self._update_summary()

    def _clear_capture(self) -> None:
        if QMessageBox.question(self, "清空本次捕获", "清空本次捕获的临时原始数据？已导出的文件仍可打开。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes:
            self.device.clear_capture.emit()

    @Slot()
    def _live_cleared(self) -> None:
        self.live_model.clear()
        self.timestrip.clear_live()
        self._saved_live_count = 0
        self._selected["live"] = None
        self.clear_display.setEnabled(False)
        if self._dataset == "live":
            self.details.set_event(None)
        self._update_summary()

    def _ensure_file_worker(self) -> None:
        if self._file_thread is not None:
            return
        worker = ReplayService()
        thread = QThread(self)
        worker.moveToThread(thread)
        self._load_file.connect(worker.load)
        self._replay_control.connect(worker.control)
        self._file_ack.connect(worker.acknowledge)
        self._export_file.connect(worker.export)
        self._history_request.connect(worker.history)
        self._seek_frame.connect(worker.seek_frame)
        self._close_file.connect(worker.shutdown)
        worker.opened.connect(self._file_opened)
        worker.changed.connect(self._replay_changed)
        worker.batch_ready.connect(self._replay_batch)
        worker.error.connect(self._notice)
        worker.exported.connect(self._exported)
        worker.history_result.connect(self._history_result)
        worker.finished.connect(thread.quit, Qt.ConnectionType.DirectConnection)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._maybe_closed)
        self._file_thread, self._file_worker = thread, worker
        thread.start()

    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "打开 PD 捕获", str(self.settings.value("pd/open_dir", "")),
                                              "捕获文件 (*.drpd *.drpd-session *.json *.hex *.txt);;所有文件 (*)")
        if path:
            self.open_capture(Path(path))

    def open_capture(self, path: Path, *, frame: int | None = None, remember_location: bool = True) -> None:
        if self._closing:
            return
        if path.suffix.casefold() == ".drpd-session":
            self.show_page(PdPage.HISTORY)
            self.history.import_session(path)
            return
        self._ensure_file_worker()
        self._history_frame = frame
        if remember_location and frame is None and path not in self._history_files:
            self.settings.setValue("pd/open_dir", str(path.parent))
        self.show_page(PdPage.REPLAY)
        self._load_file.emit(path)
        if frame is not None:
            self.show_page(PdPage.TIMESTRIP)
            self._clear_filters()
            self._seek_frame.emit(frame)

    @Slot(object)
    def _file_opened(self, path: Path) -> None:
        self.replay_model.clear()
        self._replay_generation += 1
        self._selected["replay"] = None
        if self._dataset == "replay":
            self.details.set_event(None)
        self._refresh_timeline()

    def _refresh_timeline(self):
        if self.current_page == PdPage.TIMESTRIP and self._timeline_action.isChecked():
            session = (self._replay.metadata or {}).get("session_id", "") if self._dataset == "replay" else ""
            rows = [event for event in self.filter.sourceModel().rows if event.record is not None]
            selected = self._current_event()
            if selected is not None and selected.record is None:
                selected = None
            self.timestrip.update_records(rows, self._dataset, selected,
                                          session if isinstance(session, str) else "")

    def _current_event(self):
        return self.table.currentIndex().data(CaptureTableModel.EventRole)

    def _select_timeline_frame(self, frame):
        model = self.filter.sourceModel()
        for row, event in enumerate(model.rows):
            if event.index == frame:
                target = self.filter.mapFromSource(model.index(row, 0))
                if not target.isValid():
                    self._notice("报文被当前条件筛选隐藏")
                else:
                    self.table.setCurrentIndex(target)
                    self.table.scrollTo(target)
                break

    def _filter_timeline_range(self, start, end):
        self.time_from.setText(str(start))
        self.time_to.setText(str(end))
        self._apply_filter()

    def _timeline_samples(self, session, start, end):
        self._request_history("samples", (session, (start, end)), (session, start, end))

    def _timeline_sample_bounds(self, session):
        self._request_history("sample_bounds", session, session)

    def _request_history(self, action, token, params):
        if not self._closing:
            if action in ("storage_restore", "session_import"):
                if self._history_restoring or self.device.state.capture != "idle":
                    self.history.result(action, token, None, "请先停止捕获和其他恢复操作")
                    return
                self._history_restoring = True
                self._device_changed(self.device.state)
            self._ensure_file_worker()
            self._history_request.emit(self._log_path, action, token, params)

    def _history_replay_path(self, session):
        fd, name = mkstemp(prefix=f"drpd-{session[:8]}-", suffix=".drpd", dir=self._log_path.parent)
        os.close(fd)
        path = Path(name)
        self._history_files.add(path)
        return path

    def _history_result(self, action, token, result, error):
        if action in ("storage_restore", "session_import"):
            self._history_restoring = False
            self._device_changed(self.device.state)
        self.history.result(action, token, result, error)
        if error:
            if action not in ("sessions", "query", "remove", "replay", "session_import", "session_export",
                              "storage_check", "storage_backup", "storage_restore"):
                self._notice(error)
            return
        if action == "samples":
            session, key = token
            self.timestrip.set_archived_samples(session, key, result)
        elif action == "sample_bounds":
            self.timestrip.set_archived_bounds(token, result)
        elif action == "replay":
            self.open_capture(result, frame=token)
        elif action == "storage_restore":
            self._refresh_history_cache()
            self._notice(f"数据库已恢复。恢复前备份：{result}")
        elif action == "session_import":
            self._refresh_history_cache()
        elif action == "annotations":
            generation, replay_generation, dataset, session = token
            if not result or generation != self._annotation_generation:
                return
            if dataset == "replay" and replay_generation != self._replay_generation:
                return
            model = self.replay_model if dataset == "replay" else self.live_model
            model.update_annotations(session, result)
            if self._dataset == dataset:
                self._apply_filter()
                self._update_annotation_buttons(self._current_event())
        elif action == "annotate":
            session, frame = token
            for model in (self.live_model, self.replay_model):
                if any(row.session_id == session and row.session_index == frame for row in model.rows):
                    model.update_annotations(session, {frame: result})
            self._apply_filter()
            self._update_annotation_buttons(self._current_event())

    def _flag_record(self):
        if (event := self._current_event()) is not None:
            existing = self.filter.sourceModel().annotation(event)
            self._annotate(event, Annotation(not existing.flagged, existing.note))

    def _note_record(self):
        if (event := self._current_event()) is not None:
            existing = self.filter.sourceModel().annotation(event)
            note, accepted = QInputDialog.getMultiLineText(self, "报文备注", "备注", existing.note)
            if accepted:
                self._annotate(event, Annotation(existing.flagged, note.strip()))

    def _annotate(self, event, annotation):
        if len(event.session_id) == 32:
            key = (event.session_id, event.session_index)
            self._request_history("annotate", key, (*key, annotation))

    def _toggle_stream(self):
        if self._stream_path:
            self.device.stop_stream.emit()
        else:
            path, _ = QFileDialog.getSaveFileName(self, "创建实时 CSV", "capture-live.csv", "CSV (*.csv)")
            if path:
                self.device.start_stream.emit(Path(path))

    def _stream_changed(self, path):
        self._stream_path = path
        self.stream_button.setText("停止实时 CSV" if path else "实时 CSV…")

    @Slot(object)
    def _replay_changed(self, state: ReplayState) -> None:
        metadata_changed = state.metadata != self._replay.metadata
        self._replay = state
        ready = state.state in ("ready", "playing", "paused")
        self.play.setEnabled(ready and state.state != "playing")
        self.pause.setEnabled(state.state == "playing")
        self.step.setEnabled(ready and state.state != "playing")
        self.stop_replay.setEnabled(state.path is not None and state.state != "error")
        self.replay_export.setEnabled(state.path is not None and state.state != "error" and not self._exporting)
        self.progress.setValue(round(state.progress * 1000))
        self._device_changed(self.device.state)
        if metadata_changed:
            self._refresh_timeline()

    def _choose_export(self, dataset: str, kind: str) -> None:
        ext = {"raw": "drpd", "csv": "csv", "json": "json", "diagnostics": "md"}[kind]
        directory = Path(str(self.settings.value("pd/export_dir", str(Path.home()))))
        path, _ = QFileDialog.getSaveFileName(self, "保存捕获或导出", str(directory / f"capture.{ext}"),
                                              f"{ext.upper()} 文件 (*.{ext})")
        if path:
            target = Path(path)
            self.settings.setValue("pd/export_dir", str(target.parent))
            self.export_capture(dataset, kind, target)

    def export_capture(self, dataset: str, kind: str, target: Path) -> None:
        if self._exporting or self._closing:
            return
        if dataset == "replay" and self._replay.path is None:
            return
        if dataset == "live" and not self.device.state.count:
            return
        self._ensure_file_worker()
        self._exporting = True
        self._archive_pending = dataset == "live" and kind == "raw"
        self._replay_changed(self._replay)
        if dataset == "live":
            self._waiting_export = (kind, target)
            self.device.snapshot.emit()
        else:
            self._export_file.emit(ExportJob(self._replay.path, target, kind, log_path=self._log_path))

    @Slot(object)
    def _snapshot_ready(self, snapshot) -> None:
        pending, self._waiting_export = self._waiting_export, None
        if pending is None or self._closing:
            return
        kind, target = pending
        if snapshot is None or not snapshot.count:
            self._exported(target, 0, "没有可保存的已落盘捕获")
        else:
            self._export_file.emit(ExportJob(snapshot.path, target, kind, snapshot, self._log_path))

    @Slot(object, int, str)
    def _exported(self, target, count, error) -> None:
        if self._archive_pending and not error:
            self._saved_live_count = max(self._saved_live_count, count)
        self._archive_pending = False
        self._exporting = False
        self._notice(f"导出失败：{error}" if error else f"已保存 {count} 帧到 {target.name}")
        self._replay_changed(self._replay)

    def _notice(self, message: str) -> None:
        self.notice.emit(message)

    @property
    def busy(self) -> bool:
        return (self.device.state.capture != "idle" or self.device.state.count > self._saved_live_count
                or self._replay.state == "playing" or self._exporting)

    @property
    def history_path(self) -> Path:
        return self._log_path

    @property
    def running(self) -> bool:
        return self.device.running or (self._file_thread is not None and self._file_thread.isRunning())

    def shutdown(self) -> None:
        self._closing = True
        self.device.shutdown()
        if self._file_thread is not None and self._file_thread.isRunning():
            self._file_thread.requestInterruption()
            self._close_file.emit()
        self._maybe_closed()

    @Slot()
    def _maybe_closed(self) -> None:
        if self._closing and not self._closed and not self.running:
            self._closed = True
            self.device.cleanup()
            for path in self._history_files:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).warning("Could not remove history replay file %s", path, exc_info=True)
            self.closed.emit()
