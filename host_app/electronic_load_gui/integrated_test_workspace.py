from collections import deque
from time import monotonic_ns
from types import SimpleNamespace

import pyqtgraph as pg
from PySide6.QtCore import Qt, QSignalBlocker, QTimer, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
    QSlider, QSplitter, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from .automation_dialog import AutomationDialog
from .integrated_history import IntegratedHistory
from .services.automation_runner import AutomationRunner


class IntegratedTestWorkspace(QWidget):
    """Show a bounded host-time view while the recorder keeps the complete session."""

    MAX_PD_EVENTS = 240
    SLIDER_STEPS = 100_000
    STATE_LABELS = {"IDLE": "空闲", "PREPARING": "准备记录", "RECORDING": "记录中", "DRAINING": "正在落盘",
                    "FINALIZED": "已完成", "FAILED": "记录异常"}
    CAPTURE_LABELS = {"idle": "空闲", "starting": "启动中", "running": "捕获中", "stopping": "停止中", "draining": "排空中"}

    def __init__(self, controller, parent=None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._origin = monotonic_ns()
        self._load_samples = deque(maxlen=4096)
        self._drpd_samples = deque(maxlen=1024)
        self._events = deque(maxlen=self.MAX_PD_EVENTS)
        self._pending_events = deque(maxlen=self.MAX_PD_EVENTS)
        self._live = {"electronic_load": None, "drpd": None}
        self._dirty = True
        self._history_initialized = False
        self._replay = None
        self._played_ns = 0
        self._play_anchor = None
        self._loaded_range = None
        self._manual_range = None
        self._view_data = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        controls = QHBoxLayout()
        self.session_name = QLineEdit()
        self.session_name.setAccessibleName("综合会话名称")
        self.session_name.setPlaceholderText("会话名称（可选）")
        self.session_name.setMaxLength(120)
        controls.addWidget(self.session_name, 1)
        self.start_button = QPushButton("开始记录")
        self.finish_button = QPushButton("结束记录")
        self.abort_button = QPushButton("中止记录")
        self.history_button = QPushButton("历史会话")
        self.history_button.setCheckable(True)
        self.automation_button = QPushButton("自动测试")
        self.status = QLabel()
        controls.addWidget(self.start_button)
        controls.addWidget(self.finish_button)
        controls.addWidget(self.abort_button)
        controls.addWidget(self.history_button)
        controls.addWidget(self.automation_button)
        controls.addWidget(self.status, 1)
        layout.addLayout(controls)
        self.instructions = QLabel()
        self.instructions.setWordWrap(True)
        layout.addWidget(self.instructions)
        self.session_path = QLabel()
        self.session_path.setWordWrap(True)
        self.session_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.session_path)

        self.history = IntegratedHistory(controller.store_path, self)
        self.automation = AutomationRunner(controller, self)
        self.automation_dialog = AutomationDialog(self.automation, self,
                                                  available=lambda: self._replay is None and not self.history.busy)
        self.history.hide()
        layout.addWidget(self.history)

        self.replay_controls = QWidget()
        replay = QHBoxLayout(self.replay_controls)
        replay.setContentsMargins(0, 0, 0, 0)
        self.return_live = QPushButton("返回实时")
        self.play = QPushButton("播放")
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.position.setAccessibleName("回放位置")
        self.position.setRange(0, self.SLIDER_STEPS)
        self.play_time = QLabel()
        self.raw_frame = QPushButton("查看原始帧")
        self.raw_frame.setEnabled(False)
        for widget in (self.return_live, self.play, self.position, self.play_time, self.raw_frame):
            replay.addWidget(widget, 1 if widget is self.position else 0)
        layout.addWidget(self.replay_controls)
        self.replay_controls.hide()

        devices = QHBoxLayout()
        self.load_box = QGroupBox("电子负载")
        self.drpd_box = QGroupBox("DRPD")
        self.load_values = QLabel()
        self.drpd_values = QLabel()
        QVBoxLayout(self.load_box).addWidget(self.load_values)
        QVBoxLayout(self.drpd_box).addWidget(self.drpd_values)
        devices.addWidget(self.load_box, 1)
        devices.addWidget(self.drpd_box, 1)
        layout.addLayout(devices)

        display = QHBoxLayout()
        self.follow = QCheckBox("跟随最新数据")
        self.follow.setChecked(True)
        self.window = QComboBox()
        self.window.setAccessibleName("联合波形时间窗口")
        for seconds in (30, 60, 300):
            self.window.addItem(f"最近 {seconds} 秒", seconds)
        self.window.setCurrentIndex(1)
        display.addWidget(QLabel("联合波形"))
        display.addStretch(1)
        display.addWidget(self.follow)
        display.addWidget(self.window)
        layout.addLayout(display)

        chart = pg.GraphicsLayoutWidget()
        chart.setBackground("#fbfcfe")
        chart.setAccessibleName("电子负载、DRPD 和 PD 事件的主机接收时间轴")
        self.voltage_plot = chart.addPlot(row=0, col=0)
        self.current_plot = chart.addPlot(row=1, col=0)
        self.event_plot = chart.addPlot(row=2, col=0)
        self.event_plot.setMaximumHeight(64)
        self.event_plot.setYRange(0, 1, padding=0)
        self.markers = pg.ScatterPlotItem(size=8, brush=pg.mkBrush("#8c4aa0"), pen=None)
        self.event_plot.addItem(self.markers)
        self._cursor = []
        for plot, label, unit in ((self.voltage_plot, "电压", "V"), (self.current_plot, "电流", "A"),
                                  (self.event_plot, "PD 事件", None)):
            plot.getAxis("left").setWidth(64)
            plot.setLabel("left", label, units=unit)
            if plot is not self.voltage_plot:
                plot.setXLink(self.voltage_plot)
            if plot is not self.event_plot:
                plot.hideAxis("bottom")
                plot.showGrid(x=True, y=True, alpha=0.25)
            plot.setMouseEnabled(x=True, y=False)
            plot.getViewBox().sigRangeChangedManually.connect(self._pause_follow)
            cursor = pg.InfiniteLine(angle=90, pen=pg.mkPen("#6c3a83", width=2))
            plot.addItem(cursor, ignoreBounds=True)
            cursor.hide()
            self._cursor.append(cursor)
        self.event_plot.getAxis("left").setStyle(showValues=False)
        self.event_plot.setLabel("bottom", "相对主机接收时间", units="s")

        self._curves = []
        for plot, source, field, label, color in (
            (self.voltage_plot, "electronic_load", "voltage_v", "负载电压", "#1266b5"),
            (self.voltage_plot, "drpd", "voltage", "DRPD VBUS", "#07816c"),
            (self.current_plot, "electronic_load", "current_a", "负载电流", "#1266b5"),
            (self.current_plot, "drpd", "current", "DRPD IBUS", "#07816c"),
        ):
            curve = plot.plot(pen=pg.mkPen(color, width=2), symbol="o", symbolSize=3,
                              symbolPen=None, symbolBrush=color)
            checkbox = QCheckBox(label)
            checkbox.setStyleSheet(f"color: {color}")
            checkbox.setChecked(True)
            checkbox.toggled.connect(curve.setVisible)
            display.insertWidget(display.count() - 2, checkbox)
            self._curves.append((curve, source, field))

        self.event_list = QTreeWidget()
        self.event_list.setAccessibleName("最近的 USB-PD 事件")
        self.event_list.setRootIsDecorated(False)
        self.event_list.setUniformRowHeights(True)
        self.event_list.setHeaderLabels(("主机接收（秒）", "PD 事件", "设备时间（µs）"))
        self.event_list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.event_detail = QPlainTextEdit()
        self.event_detail.setAccessibleName("所选 PD 事件详细信息")
        self.event_detail.setReadOnly(True)
        self.event_detail.setPlaceholderText("选择一条 PD 事件查看时间、报文摘要和原始记录。")
        events = QSplitter(Qt.Orientation.Horizontal)
        events.addWidget(self.event_list)
        events.addWidget(self.event_detail)
        events.setSizes([570, 420])
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(chart)
        split.addWidget(events)
        split.setSizes([390, 145])
        layout.addWidget(split, 1)

        self.start_button.clicked.connect(lambda: controller.start(self.session_name.text()))
        self.finish_button.clicked.connect(controller.finish)
        self.abort_button.clicked.connect(controller.abort)
        self.automation_button.clicked.connect(self.automation_dialog.show)
        self.automation.changed.connect(self._update_status)
        self.history_button.toggled.connect(self._history_visible)
        self.history.open_session.connect(self._open_replay)
        self.history.view_ready.connect(self._receive_view)
        self.history.work_finished.connect(self._update_status)
        self.return_live.clicked.connect(self._leave_replay)
        self.play.clicked.connect(self._toggle_play)
        self.position.valueChanged.connect(self._seek)
        self.raw_frame.clicked.connect(self._show_raw_frame)
        self.event_list.itemDoubleClicked.connect(self._show_raw_frame)
        self.follow.toggled.connect(self._request_redraw)
        self.window.currentIndexChanged.connect(self._follow_window)
        self.markers.sigClicked.connect(self._select_marker)
        self.event_list.currentItemChanged.connect(self._show_event)
        controller.changed.connect(self._update_status)
        controller.session_started.connect(self._reset)
        controller.measurement.connect(self._add_sample)
        controller.protocol_events.connect(self._add_events)
        self._timer = QTimer(self, interval=150)
        self._timer.timeout.connect(self._refresh)
        self._timer.start()
        self._update_status()

    def _request_redraw(self) -> None:
        self._dirty = True

    def _pause_follow(self) -> None:
        self.follow.setChecked(False)
        if self._replay is not None:
            self._pause_play()
            left, right = self.voltage_plot.viewRange()[0]
            self._manual_range = (max(0, left), max(0.001, right))

    def _follow_window(self) -> None:
        self.follow.setChecked(True)
        self._manual_range = None
        self._request_redraw()

    def _seconds(self, received_ns):
        origin = 0 if self._replay is not None else self._origin
        return (received_ns - origin) / 1_000_000_000

    def _reset(self) -> None:
        self._origin = self.controller.started_ns
        self._load_samples.clear()
        self._drpd_samples.clear()
        self._events.clear()
        self._pending_events.clear()
        self.event_list.clear()
        self.event_detail.clear()
        for cursor in self._cursor:
            cursor.hide()
        self._follow_window()

    @Slot(str, object, object)
    def _add_sample(self, source, sample, received_ns) -> None:
        if received_ns >= self._origin:
            samples = self._load_samples if source == "electronic_load" else self._drpd_samples
            samples.append(((received_ns - self._origin) / 1_000_000_000, sample))
            self._live[source] = sample
            self._request_redraw()

    @Slot(object)
    def _add_events(self, batch) -> None:
        for event in batch:
            if event[0][0] >= self._origin:
                self._events.append(event)
                self._pending_events.append(event)
        self._request_redraw()

    def _update_status(self) -> None:
        c = self.controller
        counts = c.progress
        automatic = self.automation.active
        self.start_button.setEnabled(c.can_start and self._replay is None and not self.history.busy and not automatic)
        self.finish_button.setEnabled(c.can_finish and not automatic)
        self.abort_button.setEnabled(c.can_abort and not automatic)
        self.history.set_available(not c.active and not automatic)
        self.history_button.setEnabled(not c.active and not automatic)
        self.automation_dialog.refresh()
        self.status.setText(f"{self.STATE_LABELS[c.state]}  ·  待写 {counts.pending}  ·  已写 {counts.written}  ·  丢失 {counts.dropped}")
        if counts.reason:
            instructions = counts.reason
        elif c.state in ("PREPARING", "RECORDING") and not c.can_finish:
            instructions = "正在建立会话并等待 DRPD 捕获启用确认。"
        elif c.can_finish:
            instructions = "DRPD 正在捕获。结束记录后会等待最后一批报文并保存会话。"
        elif c.state == "DRAINING":
            instructions = "正在等待 DRPD 排空并归档会话。"
        elif c.drpd_state.connection == "connected" and c.drpd_state.capture == "idle" and c.drpd_state.device_capture is True:
            instructions = "DRPD 仍在捕获。请在 USB PD 测试工作区点击停止捕获并等待排空。"
        elif c.state == "FINALIZED":
            instructions = "会话已归档，可在历史记录中查看、回放或导出。"
        elif c.load_connected and c.drpd_state.connection == "connected" and c.drpd_state.capture != "idle":
            instructions = "请先在 USB PD 测试工作区停止当前捕获，再开始新的综合记录。"
        else:
            instructions = "请在原工作区连接两台设备，然后开始综合记录。"
        self.instructions.setText(instructions)
        if self._replay is not None:
            row = self._replay
            self.instructions.setText(row["reason"] or "从时间轴定位采样与 PD 报文。")
            self.session_path.setText(f"{row['name']}  ·  {row['id']}")
        else:
            self.session_path.setText(f"{c.session_name}  ·  {c.session_id}" if c.path is not None else "")
        self.session_name.setEnabled(not c.active and self._replay is None)
        self.session_path.setVisible(c.path is not None or self._replay is not None)
        self.load_box.setTitle(f"电子负载  ·  {c.load_message if self._replay is None else '历史'}")
        state = c.drpd_state
        if not c.load_connected:
            self._live["electronic_load"] = None
        if state.connection != "connected":
            self._live["drpd"] = None
        connected = f"已连接 {state.port}" if state.connection == "connected" else "未连接"
        self.drpd_box.setTitle(f"DRPD  ·  {connected}  ·  {self.CAPTURE_LABELS[state.capture]}" if self._replay is None else "DRPD  ·  历史")
        self._update_readings()

    def _update_readings(self) -> None:
        gain = self.controller.load_current_gain
        if self._replay is None:
            load = self._live["electronic_load"]
            drpd = self._live["drpd"]
        else:
            gain = self._replay["metadata"]["load_display_calibration"]["current_gain"]
            load, drpd = (self._sample_at_playhead(kind) for kind in ("measurement", "analog_sample"))
        self.load_values.setText(
            f"{load.voltage_v:.3f} V    {load.current_a * gain:.3f} A    {load.power_w:.3f} W\n"
            f"左侧 {load.left_temperature_c:.1f} °C    右侧 {load.right_temperature_c:.1f} °C"
            if load is not None else "电压 —    电流 —    功率 —\n左侧 —    右侧 —"
        )
        self.drpd_values.setText(
            f"VBUS {drpd.voltage:.3f} V    IBUS {drpd.current:.3f} A\n"
            f"DUT CC1 {drpd.dut_cc1:.3f} V    CC2 {drpd.dut_cc2:.3f} V"
            if drpd is not None else "VBUS —    IBUS —\nDUT CC1 —    CC2 —"
        )

    def _refresh(self) -> None:
        if not self.isVisible():
            return
        if self._replay is not None:
            self._refresh_replay()
            return
        if not self._dirty:
            return
        self._dirty = False
        self._update_readings()
        samples = {"electronic_load": self._load_samples, "drpd": self._drpd_samples}
        end = max((series[-1][0] for series in samples.values() if series), default=0)
        # A protocol batch can arrive later than the most recent analog sample.
        end = max(end, max((self._seconds(event[0][0]) for event in self._events), default=0))
        window = self.window.currentData()
        following = self.follow.isChecked()
        start = max(0, end - window) if following else 0
        self._draw_curves(samples, start, self.controller.load_current_gain)
        self.markers.setData(spots=[{"pos": (self._seconds(event[0][0]), 0.5), "data": event}
                                    for event in self._events if self._seconds(event[0][0]) >= start])
        if following:
            self.voltage_plot.setXRange(start, max(window, end), padding=0)
        self._update_event_list()

    def _draw_curves(self, samples, start, gain) -> None:
        for curve, source, field in self._curves:
            factor = gain if source == "electronic_load" and field == "current_a" else 1.0
            visible = [(t, getattr(sample, field) * factor) for t, sample in samples[source] if t >= start]
            times, values = zip(*visible) if visible else ([], [])
            curve.setData(times, values)

    def _update_event_list(self) -> None:
        self.event_list.setUpdatesEnabled(False)
        while self._pending_events:
            event = self._pending_events.popleft()
            self._add_event_row(event)
            if self.event_list.topLevelItemCount() > self.MAX_PD_EVENTS:
                self.event_list.takeTopLevelItem(0)
        self.event_list.setUpdatesEnabled(True)

    def _add_event_row(self, event) -> None:
        timestamp, device_time, summary, _ = event
        row = QTreeWidgetItem((f"{self._seconds(timestamp[0]):.3f}", summary["label"],
                               str(device_time) if device_time is not None else "—"))
        row.setData(0, Qt.ItemDataRole.UserRole, event)
        self.event_list.addTopLevelItem(row)

    def _select_marker(self, _item, points, _mouse_event) -> None:
        if not points:
            return
        for index in range(self.event_list.topLevelItemCount()):
            row = self.event_list.topLevelItem(index)
            if row.data(0, Qt.ItemDataRole.UserRole) == points[0].data():
                self.event_list.setCurrentItem(row)
                self.event_list.scrollToItem(row)
                break

    def _show_event(self, row, _previous) -> None:
        self.raw_frame.setEnabled(row is not None and self._replay is not None)
        if row is None:
            return
        timestamp, device_time, summary, raw = row.data(0, Qt.ItemDataRole.UserRole)
        seconds = self._seconds(timestamp[0])
        self.follow.setChecked(False)
        if self._replay is not None:
            self._pause_play()
            self._played_ns = timestamp[0]
            self._update_play_position()
        left, right = self.voltage_plot.viewRange()[0]
        if not left <= seconds <= right:
            width = right - left
            left = max(0, seconds - width / 2)
            self.voltage_plot.setXRange(left, left + width, padding=0)
        for cursor in self._cursor:
            cursor.setPos(seconds)
            cursor.show()
        time_label = "主机批次接收" if summary["time_source"] == "host_batch_received" else "主机记录接收"
        self.event_detail.setPlainText(
            f"{summary['label']}  ·  {summary['message_name']}  ·  {summary['sop']}  ·  CRC {summary['crc']}\n"
            f"{time_label} {timestamp[1]}  ·  {seconds:.6f} s\n"
            f"设备时间 {device_time if device_time is not None else '—'} µs  ·  帧 {summary['drpd_frame']}\n"
            f"原始记录前 96 字节 {raw or '—'}"
        )

    def showEvent(self, event):
        super().showEvent(event)
        if not self._history_initialized:
            self._history_initialized = True
            self.history.refresh()
            self._update_status()

    def shutdown(self) -> None:
        self._pause_play()
        self.history.shutdown()

    def _history_visible(self, visible: bool) -> None:
        self.history.setVisible(visible)
        if visible:
            self.history.refresh()
            self._update_status()

    @Slot(object)
    def _open_replay(self, row) -> None:
        if self.controller.active:
            return
        self._replay = row
        self._played_ns = 0
        self._loaded_range = self._manual_range = self._view_data = None
        self._pause_play()
        self.event_list.clear()
        self.event_detail.clear()
        self._draw_curves({"electronic_load": (), "drpd": ()}, 0, 1.0)
        self.markers.setData([])
        self.replay_controls.show()
        self.history_button.setChecked(False)
        self.follow.setChecked(True)
        self._update_status()
        self._refresh_replay()

    @Slot()
    def _leave_replay(self) -> None:
        self._pause_play()
        self._replay = self._loaded_range = self._manual_range = self._view_data = None
        self.replay_controls.hide()
        self.event_list.clear()
        self.event_detail.clear()
        self._pending_events = deque(self._events, maxlen=self.MAX_PD_EVENTS)
        for cursor in self._cursor:
            cursor.hide()
        self._follow_window()
        self._update_status()

    def _pause_play(self) -> None:
        self._play_anchor = None
        self.play.setText("播放")

    @Slot()
    def _toggle_play(self) -> None:
        if self._replay is None:
            return
        if self._play_anchor is not None:
            self._pause_play()
            return
        if self._played_ns >= self._replay["duration_ns"]:
            self._played_ns = 0
        self._manual_range = None
        self.follow.setChecked(True)
        self._play_anchor = monotonic_ns() - self._played_ns
        self.play.setText("暂停")
        self._refresh_replay()

    @Slot(int)
    def _seek(self, slider_position: int) -> None:
        if self._replay is None:
            return
        self._played_ns = self._replay["duration_ns"] * slider_position // self.SLIDER_STEPS
        if self._play_anchor is not None:
            self._play_anchor = monotonic_ns() - self._played_ns
        self._manual_range = None
        self.follow.setChecked(True)
        self._refresh_replay()

    def _update_play_position(self) -> None:
        duration = self._replay["duration_ns"]
        with QSignalBlocker(self.position):
            self.position.setValue(self._played_ns * self.SLIDER_STEPS // max(1, duration))
        self.play_time.setText(f"{self._played_ns / 1e9:.3f} / {duration / 1e9:.3f} 秒")
        for cursor in self._cursor:
            cursor.setPos(self._played_ns / 1e9)
            cursor.show()

    def _refresh_replay(self) -> None:
        duration = self._replay["duration_ns"]
        if self._play_anchor is not None:
            self._played_ns = min(duration, monotonic_ns() - self._play_anchor)
            if self._played_ns >= duration:
                self._pause_play()
        self._update_play_position()
        left, right, begin, end = self._replay_bounds()
        if self._manual_range is None:
            self.voltage_plot.setXRange(left, right, padding=0)
        if self._loaded_range is None or not (self._loaded_range[0] <= begin <= end <= self._loaded_range[1]):
            # Fetch ahead of the cursor so ordinary playback does not query on each tick.
            self.history.load_view((self._replay["id"], max(0, begin - 5_000_000_000), min(duration, end + 5_000_000_000)))
        self._update_readings()

    def _replay_bounds(self) -> tuple:
        if self._manual_range is None:
            width = self.window.currentData()
            left = max(0, self._played_ns / 1e9 - width / 2)
            right = left + width
        else:
            left, right = self._manual_range
        duration = self._replay["duration_ns"]
        return left, right, min(duration, int(left * 1e9)), min(duration, int(right * 1e9))

    @Slot(object, object)
    def _receive_view(self, request, view) -> None:
        if self._replay is None or request[0] != self._replay["id"]:
            return
        _, _, begin, end = self._replay_bounds()
        if not request[1] <= begin <= end <= request[2]:
            self._refresh_replay()
            return
        self._loaded_range = request[1:]
        self._view_data = view
        gain = self._replay["metadata"]["load_display_calibration"]["current_gain"]
        samples = {source: [(row["offset_ns"] / 1e9, SimpleNamespace(**row["payload"])) for row in view[kind]]
                   for source, kind in (("electronic_load", "measurement"), ("drpd", "analog_sample"))}
        self._draw_curves(samples, 0, gain)
        self.event_list.clear()
        spots = []
        for row in view["protocol_event"]:
            payload = row["payload"]
            event = ((row["offset_ns"], row["timestamp_utc"]), row["device_timestamp_us"], payload, payload["raw_hex"][:192])
            self._add_event_row(event)
            spots.append({"pos": (row["offset_ns"] / 1e9, 0.5), "data": event})
        self.markers.setData(spots=spots)
        self._update_readings()

    def _sample_at_playhead(self, kind):
        if self._view_data is None or not self._loaded_range[0] <= self._played_ns <= self._loaded_range[1]:
            return None
        samples = self._view_data[kind]
        for row in reversed(samples):
            if row["offset_ns"] <= self._played_ns:
                return SimpleNamespace(**row["payload"])
        return None

    def _show_raw_frame(self, *_):
        row = self.event_list.currentItem()
        if self._replay is None or row is None:
            return
        _, _, summary, _ = row.data(0, Qt.ItemDataRole.UserRole)
        dialog = QDialog(self)
        dialog.setWindowTitle(f"DRPD 原始帧 {summary['drpd_frame']}")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(f"DRPD 会话 {summary['drpd_session_id']}"))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        raw = summary["raw_hex"]
        text.setPlainText("\n".join(raw[i:i+64] for i in range(0, len(raw), 64)))
        layout.addWidget(text)
        dialog.resize(560, 320)
        dialog.exec()
