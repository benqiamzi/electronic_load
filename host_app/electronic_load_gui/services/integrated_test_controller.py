from pathlib import Path
from time import monotonic_ns
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from .integrated_test_recorder import IntegratedTestRecorder
from .prototype_session_recorder import CSV_FIELDS, DRPD_CSV, LOAD_CSV, RecorderProgress
from .prototype_test_event import PrototypeTestEvent, host_timestamp


class IntegratedTestController(QObject):
    """Observe the existing GUI-thread device facades and manage local recording."""

    changed = Signal()
    session_started = Signal()
    recording_finished = Signal()
    measurement = Signal(str, object, object)
    recorded_measurement = Signal(str, object, object, object)
    protocol_events = Signal(object)

    def __init__(self, load, drpd, path: Path, pd_history: Path, parent=None, *, load_current_gain=1.0,
                 recorder_factory=IntegratedTestRecorder) -> None:
        super().__init__(parent)
        self.load = load
        self.drpd = drpd
        self.store_path = path
        self.pd_history = pd_history
        self.load_current_gain = load_current_gain
        self.state = "IDLE"
        self.session_id = ""
        self.session_name = ""
        self.started_ns = 0
        self.progress = RecorderProgress()
        self.drpd_state = drpd.state
        self.load_connected = load.is_connected
        self.load_identity = ""
        self.load_message = "未连接"
        self._load_status = None
        self._recorder = None
        self._recorder_factory = recorder_factory
        self._capture_session = ""
        self._capture_progress = None
        self._accepting = False
        self._sequence = 0
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._update_recorder)
        load.identity_changed.connect(self._load_identity)
        load.connection_changed.connect(self._load_connection)
        load.status_updated.connect(self._on_load_status)
        load.measurements_updated.connect(self._load_measurement)
        load.error_occurred.connect(self._load_error)
        drpd.changed.connect(self._drpd_changed)
        drpd.telemetry_sampled.connect(self._drpd_sample)
        drpd.batch_ready.connect(self._protocol_batch)
        drpd.error.connect(self._drpd_error)

    @property
    def active(self) -> bool:
        return self.state in ("PREPARING", "RECORDING", "DRAINING")

    @property
    def path(self) -> Path | None:
        return self._recorder.path if self._recorder is not None else None

    @property
    def peak_commit_latency_ns(self) -> int:
        return self._recorder.peak_commit_latency_ns if self._recorder is not None else 0

    @property
    def can_start(self) -> bool:
        return not self.active and self._devices_ready()

    def _devices_ready(self) -> bool:
        return (self.load_connected and self.drpd_state.connection == "connected" and self.drpd_state.capture == "idle"
                and self.drpd_state.device_capture is False and not self.drpd_state.role_changing
                and not self.drpd_state.capture_recovery_pending)

    @property
    def can_finish(self) -> bool:
        return self.state == "RECORDING" and self.drpd_state.capture_owner == self.session_id

    @property
    def can_abort(self) -> bool:
        return self._accepting

    @property
    def load_status(self):
        return self._load_status

    @Slot(str)
    def start(self, name: str = "") -> None:
        if not self.can_start:
            return
        self.session_id = uuid4().hex
        self.started_ns, started_at = host_timestamp()
        self.session_name = name.strip()[:120] or f"综合测试 {started_at[:19].replace('T', ' ')} UTC"
        self._sequence = 0
        self._capture_session = ""
        self._capture_progress = None
        self.progress = RecorderProgress()
        state = self.drpd_state
        metadata = {
            "session_id": self.session_id, "name": self.session_name, "started_at": started_at,
            "started_monotonic_ns": self.started_ns,
            "devices": {
                "electronic_load": {"identity": self.load_identity, "firmware_version": self.load_identity.split(",")[-1],
                                    "port": self.load.transport.port_name, "poll_interval_ms": 100},
                "drpd": {"identity": state.identity, "firmware_version": state.firmware, "port": state.port,
                         "telemetry_target_interval_ms": 500, "capture_cycle_ns": state.cycle_ns},
            },
            "timeline": "relative_monotonic_ns", "load_measurements": "raw_device_values",
            "load_display_calibration": {"version": 1, "current_gain": self.load_current_gain},
        }
        self._recorder = self._recorder_factory(self.store_path, metadata, self.pd_history)
        self.state = "PREPARING"
        self._accepting = True
        self.session_started.emit()
        self._record("system", "session_started", {}, (self.started_ns, started_at))
        self._recorder.start()
        self._timer.start()
        self.changed.emit()

    @Slot()
    def finish(self) -> None:
        if not self.can_finish:
            return
        self._record("system", "stop_requested", {"drpd_session_id": self._capture_session})
        self.state = "DRAINING"
        self._capture_progress = monotonic_ns()
        self.drpd.stop_owned_capture.emit(self.session_id)
        self.changed.emit()

    def _complete_capture(self) -> None:
        state = self.drpd_state
        self._record("system", "session_stopped", {
            "drpd_session_id": state.capture_session_id, "drpd_capture_drained": state.capture_drained,
            "drpd_device_queue": state.queue, "drpd_pending": state.metrics.pending,
        })
        self._recorder.capture_id = self._capture_session
        self._stop_recording()

    @Slot()
    def abort(self) -> None:
        self._abort("用户中止综合记录")

    def shutdown(self) -> None:
        self._abort("软件退出时综合记录尚未结束")

    def _abort(self, reason: str) -> None:
        if not self._accepting:
            return
        self._record("system", "error", {"message": reason})
        self.drpd.stop_owned_capture.emit(self.session_id)
        self._recorder.capture_id = self._capture_session
        self._stop_recording(reason)

    def _stop_recording(self, reason: str = "") -> None:
        self._accepting = False
        self._capture_progress = None
        self._recorder.stop(reason)
        self.state = "DRAINING"
        self.changed.emit()

    @Slot()
    def _update_recorder(self) -> None:
        progress = self._recorder.progress
        changed = progress != self.progress
        self.progress = progress
        if progress.reason and self._accepting:
            self._abort(progress.reason)
        if self._recorder.done.is_set():
            self.progress = self._recorder.progress
            self.state = "FAILED" if self.progress.reason else "FINALIZED"
            self._timer.stop()
            self.changed.emit()
            self.recording_finished.emit()
            return
        if self.state == "PREPARING" and self._recorder.ready.is_set() and self._capture_progress is None:
            if not self._devices_ready():
                self._abort("设备状态已变化或 DRPD 已被独立工作区占用")
            else:
                self._capture_progress = monotonic_ns()
                self.drpd.start_owned_capture.emit(self.session_id)
        if self._capture_progress is not None:
            elapsed = monotonic_ns() - self._capture_progress
            if self.state == "PREPARING" and elapsed > 10_000_000_000:
                self._abort("DRPD 启动捕获读回超时")
            elif self.state == "DRAINING" and elapsed > 30_000_000_000:
                self._abort("DRPD 停止后超过 30 秒未见排空进展")
        if changed:
            self.changed.emit()

    def _record(self, source, kind, payload, timestamp=None, device_timestamp=None) -> int | None:
        if not self._accepting:
            return
        received_ns, received_at = timestamp if timestamp is not None else host_timestamp()
        if received_ns < self.started_ns:
            return
        self._sequence += 1
        event = PrototypeTestEvent(self.session_id, self._sequence, source, kind, received_at,
                                   received_ns, device_timestamp, payload)
        if self._recorder.submit(event):
            return self._sequence

    @Slot(str)
    def _load_identity(self, identity: str) -> None:
        self.load_identity = identity

    @Slot(bool, str)
    def _load_connection(self, connected: bool, message: str) -> None:
        was_connected = self.load_connected
        self.load_connected = connected
        self.load_message = message
        if not connected:
            self._load_status = None
            self.load_identity = ""
        self._record("electronic_load", "device_status", {"connected": connected, "message": message})
        if was_connected and not connected:
            self._abort("电子负载已断开")
        self.changed.emit()

    @Slot(object)
    def _on_load_status(self, status) -> None:
        if status != self._load_status:
            self._load_status = status
            self._record("electronic_load", "device_status", {"state": status.state, "fault": status.fault,
                                                               "requested_current_a": status.requested_current_a})

    @Slot(object)
    def _load_measurement(self, sample) -> None:
        arrival_ns, arrival_at = (0, "")
        if sample.received_at is None or not sample.received_monotonic_s:
            arrival_ns, arrival_at = host_timestamp()
        received_ns = int(sample.received_monotonic_s * 1_000_000_000) if sample.received_monotonic_s else arrival_ns
        received_at = sample.received_at.isoformat() if sample.received_at is not None else arrival_at
        sequence = self._record("electronic_load", "measurement",
                                {key: getattr(sample, key) for key in CSV_FIELDS[LOAD_CSV]}, (received_ns, received_at))
        self.recorded_measurement.emit("electronic_load", sample, received_ns, sequence)
        self.measurement.emit("electronic_load", sample, received_ns)

    @Slot(object)
    def _drpd_sample(self, sample) -> None:
        received_ns = sample.received_monotonic_ns if sample.received_monotonic_ns is not None else monotonic_ns()
        sequence = self._record("drpd", "analog_sample", {key: getattr(sample, key) for key in CSV_FIELDS[DRPD_CSV]},
                                (received_ns, sample.received_at.isoformat()), sample.timestamp_us)
        self.recorded_measurement.emit("drpd", sample, received_ns, sequence)
        self.measurement.emit("drpd", sample, received_ns)

    @Slot(object, int)
    def _protocol_batch(self, batch, token: int) -> None:
        # UsbPdWorkspace still owns acknowledgement of this batch.
        fallback = None
        display = []
        for position, event in enumerate(batch, 1):
            if event.received_monotonic_ns is None or event.received_at is None:
                if fallback is None:
                    fallback = host_timestamp()
                timestamp = fallback
                time_source = "host_batch_received"
            else:
                timestamp = (event.received_monotonic_ns, event.received_at.isoformat())
                time_source = "host_record_received"
            device_timestamp = event.timestamp_us if event.record is not None else None
            label = event.event_type or event.message_name
            summary = {"label": label, "message_name": event.message_name, "event_type": event.event_type,
                       "sop": event.sop, "crc": event.crc, "sender": event.sender,
                       "provenance": event.provenance, "time_source": time_source,
                       "drpd_session_id": event.session_id, "drpd_frame": event.session_index,
                       "batch_token": token, "batch_position": position, "batch_size": len(batch)}
            raw = event.record.raw_payload if event.record is not None else b""
            display.append((timestamp, device_timestamp, summary, raw[:96].hex()))
            if self._accepting and event.session_id == self._capture_session:
                self._record("drpd", "protocol_event", {**summary, "raw_hex": raw.hex()}, timestamp, device_timestamp)
        if display:
            self.protocol_events.emit(display)

    @Slot(object)
    def _drpd_changed(self, state) -> None:
        previous = self.drpd_state
        self.drpd_state = state
        before = (previous.connection, previous.capture, previous.capture_drained)
        after = (state.connection, state.capture, state.capture_drained)
        if self._accepting:
            owned = state.capture_owner == self.session_id
            if before != after:
                self._record("drpd", "device_status", {"connection": state.connection, "capture": state.capture,
                                                       "drpd_session_id": state.capture_session_id,
                                                       "capture_drained": state.capture_drained})
            if previous.connection == "connected" and state.connection != "connected":
                self._abort("DRPD 已断开")
            elif self.state == "PREPARING" and state.capture != "idle" and not owned:
                self._abort("DRPD 已被独立工作区占用")
            elif owned:
                self._capture_changed(previous, state)
        if (*before, previous.device_capture, previous.role_changing, previous.identity) != (
                *after, state.device_capture, state.role_changing, state.identity):
            self.changed.emit()

    def _capture_changed(self, previous, state) -> None:
        if state.capture == "running" and self.state == "PREPARING":
            self._capture_session = state.capture_session_id
            self._capture_progress = None
            self.state = "RECORDING"
            self._record("system", "capture_started", {"drpd_session_id": self._capture_session})
        elif state.capture == "idle" and previous.capture != "idle":
            if (self.state == "DRAINING" and state.capture_session_id == self._capture_session
                    and state.capture_drained and state.device_capture is False and state.queue == 0
                    and state.metrics.pending == 0 and not state.waiting_for_ui):
                self._complete_capture()
            else:
                self._abort("DRPD 捕获在确认队列排空前结束")
        elif state.capture in ("stopping", "draining"):
            if self.state != "DRAINING":
                self._abort("DRPD 捕获被外部停止")
            elif (state.capture, state.queue, state.metrics.received, state.metrics.pending) != (
                    previous.capture, previous.queue, previous.metrics.received, previous.metrics.pending):
                self._capture_progress = monotonic_ns()

    @Slot(str)
    def _load_error(self, message: str) -> None:
        self._record("electronic_load", "error", {"message": message})

    @Slot(str)
    def _drpd_error(self, message: str) -> None:
        self._record("drpd", "error", {"message": message})
