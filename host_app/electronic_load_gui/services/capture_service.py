import csv
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import logging
from pathlib import Path
from time import monotonic_ns, perf_counter_ns
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from ..devices.drpd.device import DrpdDevice
from .analysis_service import AnalysisService
from .capture_file import CaptureJournal, CaptureSnapshot
from .log_service import LogService
from .sink_capabilities import SINK_FIRMWARE, SinkCapabilities, SinkRequest
from .source_inquiry import InquiryRequest, SourceInquiry
from .telemetry_service import BusRole, Protection, TelemetryService


@dataclass(frozen=True, slots=True)
class CaptureMetrics:
    """Host counters for the current raw journal."""

    received: int = 0
    archived: int = 0
    capture_read_errors: int = 0
    analysis_errors: int = 0
    analysis_ns: int = 0
    crc_unavailable: int = 0
    journal_errors: int = 0
    pending: int = 0
    peak_pending: int = 0
    backpressure_count: int = 0

    @property
    def analyzed(self) -> int:
        return self.received - self.analysis_errors


@dataclass(frozen=True, slots=True)
class DeviceState:
    connection: str = "disconnected"
    port: str = ""
    identity: str = ""
    firmware: str = ""
    role: str = ""
    attach: str = ""
    role_changing: bool = False
    inquiry_busy: bool = False
    sink_state: str = ""
    device_capture: bool | None = None
    capture: str = "idle"
    cycle_ns: float | None = None
    last_communication: str = ""
    error: str = ""
    queue: int | None = None
    peak_queue: int = 0
    count: int = 0
    crc_errors: int = 0
    diagnostic_count: int = 0
    waiting_for_ui: bool = False
    epr_config: str = ""
    firmware_epr_count: int | None = None
    epr_observed: bool = False
    epr_pdo_count: int = 0
    metrics: CaptureMetrics = CaptureMetrics()
    capture_session_id: str = ""
    capture_drained: bool = False
    capture_owner: str = ""
    recovered_capture_session_id: str = ""
    capture_recovery_pending: bool = False

    @property
    def can_switch_role(self) -> bool:
        return self.connection == "connected" and bool(self.role) and not self.role_changing and not self.inquiry_busy

    @property
    def can_inquire_source(self) -> bool:
        return (self.connection == "connected" and self.firmware == SINK_FIRMWARE and self.role == "SINK"
                and self.attach == "ATTACHED" and not self.role_changing and not self.inquiry_busy)


class CaptureService(QObject):
    """Own DRPD I/O, analysis and the raw journal on a single worker thread."""

    changed = Signal(object)
    batch_ready = Signal(object, int)
    error = Signal(str)
    snapshot_ready = Signal(object)
    capture_cleared = Signal()
    finished = Signal()
    history_error = Signal(str)
    session_sample = Signal(str, object)
    stream_changed = Signal(str)
    automation_reply = Signal(str, object, str)

    def __init__(self, journal_path: Path, device_factory=DrpdDevice, log_path: Path | None = None) -> None:
        super().__init__()
        self._path = journal_path
        self._log_path = log_path
        self._history = None
        self._indexing = False
        self._session_id = ""
        self._session_index = 0
        self._last_sample_us = None
        self._csv_file = None
        self._csv = None
        self._device = device_factory(self)
        self._protocol = self._device.protocol
        self._transport = self._device.transport
        self._capture = self._device.capture
        self._state = DeviceState()
        self._metrics = CaptureMetrics()
        self._analysis = AnalysisService()
        self._journal = None
        self._batch = []
        self._token = 0
        self._waiting = None
        self._disconnecting = False
        self._closing = False
        self._automation_guard = False
        self._interrupted_capture = None
        self._recovering_capture = False
        self._disk_failed = False
        self.telemetry = TelemetryService(
            self._protocol,
            lambda: self._state.connection == "connected" and self._state.capture in ("idle", "running")
            and not self._state.role_changing and self._waiting is None,
            self,
            can_write=lambda: not self._automation_guard,
        )
        self.telemetry.sampled.connect(self._sample)
        self.telemetry.changed.connect(self._telemetry_status)
        self.sink_capabilities = SinkCapabilities(self._protocol, self)
        self.source_inquiry = SourceInquiry(self._protocol, self)
        self.source_inquiry.changed.connect(lambda result: self._publish(inquiry_busy=result.busy))
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self._poll)
        self._capture.capture_received.connect(self._receive)
        self._capture.capture_count_changed.connect(self._queue_count)
        self._capture.drain_finished.connect(self._drain_finished)
        self._capture.error_occurred.connect(self._capture_error)
        self._transport.error_occurred.connect(self._error)
        self._protocol.disconnected.connect(self._disconnected)

    def _publish(self, **changes) -> None:
        state = replace(self._state, metrics=self._metrics, **changes)
        if state != self._state:
            self._state = state
            self.changed.emit(state)

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%H:%M:%S")

    @Slot(str)
    def connect_port(self, port: str) -> None:
        if self._transport.is_open or self._closing:
            return
        self._publish(connection="connecting", port=port, error="", identity="", firmware="", sink_state="",
                      cycle_ns=None, queue=None, device_capture=None, last_communication="", epr_config="",
                      firmware_epr_count=None, recovered_capture_session_id="", capture_recovery_pending=False)
        if not self._transport.open(port):
            self._publish(connection="error", port="")
            return
        self._protocol.query_text("*IDN?", self._identified, errback=self._connection_error)

    def _identified(self, value: str) -> None:
        fields = next(csv.reader([value]), [])
        if len(fields) < 4 or fields[1].strip().casefold() != "dr.pd":
            self._connection_error(f"所选端口的设备标识不是 Dr. PD：{value}")
            return
        self._publish(identity=value, firmware=fields[-1], last_communication=self._now())
        self._capture.get_cycle_time(self._connected_cycle, errback=self._connection_error)

    def _connected_cycle(self, value: float) -> None:
        self._publish(cycle_ns=value)
        self._protocol.query_text("BUS:CC:CAP:EN?", self._connected_capture, errback=self._connection_error)

    def _connected_capture(self, value: str) -> None:
        if value not in ("ON", "OFF"):
            self._connection_error(f"DRPD 返回了未知捕获开关状态：{value}")
            return
        interrupted = self._interrupted_capture
        self._recovering_capture = bool(interrupted and interrupted[:2] == (self._state.identity, self._session_id)
                                        and self._journal is not None)
        if self._recovering_capture:
            self._publish(connection="connected", last_communication=self._now(), device_capture=value == "ON",
                          capture="stopping", capture_session_id=self._session_id, capture_owner=interrupted[2],
                          capture_recovery_pending=True)
            if value == "ON":
                self._set_capture(False, self._capture_off)
            else:
                self._capture_off()
        else:
            self._publish(connection="connected", last_communication=self._now(), device_capture=value == "ON")
        self.refresh_status()
        self.telemetry.activate(self._state.firmware)

    @Slot()
    def refresh_status(self) -> None:
        if self._state.connection != "connected" or self._state.role_changing:
            return
        if self._state.capture == "idle":
            self._protocol.query_text("BUS:CC:CAP:EN?", self._refresh_capture_switch,
                                      errback=self._error, key="ui-capture-switch")
            self._capture.get_capture_count(errback=self._error)
        self._protocol.query_text("BUS:CC:ROLE?", self._refresh_role, errback=self._error, key="ui-bus-role")

    def _refresh_capture_switch(self, value: str) -> None:
        if self._state.capture != "idle":
            return
        if value in ("ON", "OFF"):
            self._publish(device_capture=value == "ON", last_communication=self._now())
        else:
            self._publish(device_capture=None)
            self._error(f"DRPD 返回了未知捕获开关状态：{value}")

    def _refresh_role(self, value: str) -> None:
        if self._state.role_changing:
            return
        role = BusRole.parse(value)
        self._publish(role=role.role, attach=role.attach, last_communication=self._now())
        self.telemetry.update_role(role)
        if role.role != "SINK":
            self._publish(sink_state="", epr_config="", firmware_epr_count=None)
            return

        def sink_status(value):
            self._publish(sink_state=value, last_communication=self._now())

        def epr_state(value):
            self._publish(epr_config=value if value in ("ON", "OFF") else "",
                          last_communication=self._now())

        def epr_count(value):
            self._publish(firmware_epr_count=int(value) if len(value) <= 10 and value.isdecimal() else None,
                          last_communication=self._now())

        self._protocol.query_text("SINK:STATUS?", sink_status, errback=self._error, key="ui-sink-status")
        self._protocol.query_text("SINK:EPR:EN?", epr_state, errback=self._error, key="ui-epr-state")
        self._protocol.query_text("SINK:CAP:EPR:COUNT?", epr_count, errback=self._error, key="ui-epr-count")

    @Slot(str)
    def set_bus_role(self, target: str) -> None:
        if self._automation_guard:
            self._error("自动测试正在使用 DRPD")
            return
        state = self._state
        if (target not in ("OBSERVER", "SINK") or target == state.role or not state.can_switch_role
                or self.sink_capabilities.requesting):
            return
        self._publish(role_changing=True, error="")
        self.sink_capabilities.clear()

        def finished(error=None):
            if self._state.connection != "connected" or not self._state.role_changing:
                return
            self._publish(role_changing=False)
            if error is not None:
                self._error(error)
            self.refresh_status()

        def role_received(value):
            role = BusRole.parse(value)
            self._publish(role=role.role, attach=role.attach, sink_state="", epr_config="",
                          firmware_epr_count=None, last_communication=self._now())
            self.telemetry.update_role(role)
            if role.role != target:
                finished(f"角色读回为 {role.role}，请求为 {target}")
                return

            def completed(line):
                protection = Protection.parse(line)
                self.telemetry.update_role(role, protection)
                finished(None if protection.status == "ENABLED" else
                         f"{role.role} 已读回，VBUS 状态为 {protection.status}")

            self._protocol.query_text("BUS:VBUS:STAT?", completed,
                                      errback=lambda error: finished(f"{role.role} 已读回，VBUS 状态查询失败 · {error}"))

        def written():
            self._protocol.query_text("BUS:CC:ROLE?", role_received, errback=finished)

        self._protocol.command(f"BUS:CC:ROLE {target}", callback=written, errback=finished)

    @Slot()
    def read_sink_capabilities(self) -> None:
        if not self._automation_guard and self._can_control_sink():
            self.sink_capabilities.refresh()

    @Slot(object)
    def request_sink_pdo(self, request: SinkRequest) -> None:
        if self._automation_guard:
            self._error("自动测试期间禁止切换 PDO")
            return
        if self._can_control_sink() and not self._state.inquiry_busy:
            session = self._session_id if self._state.capture == "running" else ""
            self.sink_capabilities.request(request, session)

    def _can_control_sink(self) -> bool:
        state = self._state
        return (state.connection == "connected" and state.role == "SINK" and not state.role_changing
                and state.firmware == SINK_FIRMWARE)

    @Slot()
    def query_source(self) -> None:
        self.send_source_inquiry(InquiryRequest("GET_SOURCE_CAP"))

    @Slot(object)
    def send_source_inquiry(self, request: InquiryRequest) -> None:
        if self._automation_guard:
            self._error("自动测试正在核对源端响应")
            return
        if self._state.can_inquire_source and not self.sink_capabilities.requesting:
            session = self._session_id if self._state.capture == "running" else ""
            self.source_inquiry.send(request, session)

    @Slot(bool)
    def set_automation_guard(self, active: bool) -> None:
        self._automation_guard = active

    @Slot(str, str)
    def automation_query(self, token: str, action: str) -> None:
        def failed(message):
            self.automation_reply.emit(token, None, str(message))

        if action == "cancel_spr" and self._automation_guard:
            self.sink_capabilities.clear()
        elif not self._automation_guard or not self._state.can_inquire_source or self.sink_capabilities.requesting:
            failed("DRPD SINK 未就绪或已有控制请求")
        elif action == "prepare_spr":
            def readback(state):
                if state != "OFF":
                    failed("DRPD 未确认禁止进入 EPR")
                    return
                self._publish(epr_config=state)
                self.automation_reply.emit(token, {"epr_entry": state}, "")

            def checked_error(line):
                if line.startswith("0,"):
                    self._protocol.query_text("SINK:EPR:EN?", readback, errback=failed)
                else:
                    failed(f"DRPD 禁止 EPR 失败 · {line}")

            def current_policy(state):
                if state == "OFF":
                    readback(state)
                elif state == "ON":
                    self._protocol.command("SINK:EPR:EN OFF", errback=failed, callback=lambda: self._protocol.query_text(
                        "SYST:ERR?", checked_error, errback=failed))
                else:
                    failed(f"DRPD EPR 配置无效 · {state}")

            self._protocol.query_text("SINK:EPR:EN?", current_policy, errback=failed)
        elif action == "read_spr_pdos" and self._state.capture == "running":
            def received(snapshot):
                if snapshot.error:
                    failed(snapshot.error)
                else:
                    self.automation_reply.emit(token, snapshot.pdos, "")

            self.sink_capabilities.refresh(received, allow_unknown=True)
        elif action in ("read_contract", "read_contract_before_enable"):
            ready_deadline_ns = monotonic_ns() + 1_000_000_000

            def read_state():
                if not self._automation_guard or not self._state.can_inquire_source or self.sink_capabilities.requesting:
                    failed("DRPD SINK 未就绪或已有控制请求")
                    return
                self._protocol.query_text("SINK:STATUS?", ready, errback=failed)

            def ready(status):
                if status != "PE_SNK_READY":
                    if (action == "read_contract_before_enable" and monotonic_ns() < ready_deadline_ns
                            and status in ("PE_SNK_SELECT_CAPABILITY", "PE_SNK_TRANSITION_SINK", "PE_SNK_GET_PPS_STATUS")):
                        QTimer.singleShot(50, self, read_state)
                    else:
                        failed(f"DRPD 当前供电状态为 {status}")
                    return
                self.sink_capabilities.read_contract(
                    lambda kind, mv, ma: self.automation_reply.emit(token, {"kind": kind, "voltage_v": mv / 1000,
                                                                           "current_a": ma / 1000}, ""), failed)

            read_state()
        elif action == "source_capabilities" and self._state.capture == "running" and not self.source_inquiry.busy:
            self.source_inquiry.send(InquiryRequest("GET_SOURCE_CAP"), self._session_id,
                                     lambda result: self.automation_reply.emit(token, result, ""))
        else:
            failed("DRPD 当前无法执行此测试查询")

    @Slot(str, object)
    def automation_spr_request(self, token: str, request: SinkRequest) -> None:
        def failed(message):
            self.automation_reply.emit(token, None, str(message))

        if (not self._automation_guard or not self._state.can_inquire_source or self._state.capture != "running"
                or not self._state.capture_owner or self._state.epr_config != "OFF"
                or request.pdo.kind not in ("FIXED", "SPR_PPS") or request.voltage_mv > 20_000):
            failed("自动请求要求 SPR、活动捕获和不超过 20 V 的 Fixed 或 PPS 档位")
            return

        def completed(snapshot):
            attempt = snapshot.attempt
            if attempt is None:
                failed(snapshot.request_message)
                return
            result = {"verified": attempt.verified, "status": snapshot.request_status, "message": attempt.result,
                      "capture_id": attempt.capture_session, "frames": attempt.frames,
                      "voltage_mv": snapshot.negotiated_mv, "current_ma": snapshot.negotiated_ma}
            self.automation_reply.emit(token, result, "" if attempt.verified else attempt.result)

        self.sink_capabilities.request(request, self._session_id, completed=completed)

    @Slot()
    @Slot(str)
    def start(self, owner: str = "") -> None:
        if self._automation_guard and not owner:
            self._error("自动测试正在使用 DRPD 捕获")
            return
        if self._state.capture_recovery_pending:
            self._error("旧捕获尚未确认排空，请重新连接 DRPD")
            return
        if (self._state.connection != "connected" or self._state.capture != "idle"
                or self._state.role_changing or self._closing):
            return
        if self._state.device_capture is True or (owner and self._state.device_capture is not False):
            return
        if not self._open_capture_segment():
            return
        self._publish(capture="starting", capture_session_id=self._session_id, capture_drained=False, capture_owner=owner,
                      recovered_capture_session_id="", error="", peak_queue=0, epr_observed=False, epr_pdo_count=0)
        self._set_capture(True, self._started)

    def _open_capture_segment(self, *, recovered=False) -> bool:
        if self._disk_failed:
            self._error("捕获文件写入失败。请保存可读部分并清空本次捕获后重试。")
            return False
        session_id = uuid4().hex
        metadata = {
            "session_id": session_id, "firmware_version": self._state.firmware, "port": self._state.port,
            "device_identity": self._state.identity, "provenance": "real", "capture_cycle_ns": self._state.cycle_ns,
        }
        if recovered:
            metadata["recovered_without_owner"] = True
        try:
            if self._journal is None:
                self._journal = CaptureJournal(self._path, metadata)
            else:
                self._journal.boundary(**metadata)
                self._journal.flush()
        except OSError as exc:
            self._disk_failed = True
            self._metrics = replace(self._metrics, journal_errors=self._metrics.journal_errors + 1)
            self._error(f"无法写入捕获文件：{exc}")
            return False
        self._session_id, self._session_index = session_id, 0
        self._last_sample_us = None
        self._indexing = self._log_path is not None
        if self._indexing:
            self._index(lambda db: db.start(session_id, metadata))
        self._analysis.reset()
        return True

    def _set_capture(self, enabled: bool, complete) -> None:
        setting = "ON" if enabled else "OFF"

        def confirmed(value):
            actual = value == "ON" if value in ("ON", "OFF") else None
            self._publish(device_capture=actual, last_communication=self._now())
            if value != setting:
                self._capture_switch_error(f"DRPD 捕获开关未切换到 {setting}，回读为 {value}")
            else:
                complete()

        def written():
            self._protocol.query_text("BUS:CC:CAP:EN?", confirmed, errback=self._capture_switch_error)

        self._protocol.command(f"BUS:CC:CAP:EN {setting}", callback=written, errback=self._capture_switch_error)

    def _started(self) -> None:
        if self._state.capture == "starting":
            self._publish(capture="running")
            self._timer.start()
            self._poll()

    @Slot()
    def stop(self) -> None:
        state = self._state
        if (state.capture == "idle" and state.connection == "connected" and state.device_capture is True
                and not state.capture_recovery_pending and not state.role_changing and not self._automation_guard):
            if not self._open_capture_segment(recovered=True):
                return
            self._recovering_capture = True
            self._publish(capture="stopping", capture_session_id=self._session_id, capture_owner="",
                          capture_drained=False, capture_recovery_pending=True,
                          recovered_capture_session_id="", error="", peak_queue=0)
        elif state.capture not in ("running", "starting"):
            return
        self._timer.stop()
        self._publish(capture="stopping")
        self._set_capture(False, self._capture_off)

    @Slot(str)
    def stop_owned(self, owner: str) -> None:
        if owner and owner == self._state.capture_owner:
            self.stop()

    def _capture_off(self) -> None:
        if self._disk_failed:
            self._stopped()
            return
        self._publish(capture="draining")
        self._timer.start()
        self._poll()

    def _stopped(self, *, drained: bool = False) -> None:
        self._timer.stop()
        self.stop_stream()
        self._index(lambda db: db.finish(self._session_id))
        logging.getLogger(__name__).info("Capture stopped. Device queue peak %d; firmware drop count unavailable",
                                         self._state.peak_queue)
        recovered = self._session_id if self._recovering_capture and drained else ""
        if recovered:
            self._interrupted_capture = None
        self._recovering_capture = False
        self._publish(capture="idle", capture_drained=drained, waiting_for_ui=False, recovered_capture_session_id=recovered,
                      capture_recovery_pending=self._state.capture_recovery_pending and not drained)
        if self._disconnecting:
            self._transport.close()

    @Slot()
    def _poll(self) -> None:
        if self._state.capture not in ("running", "draining"):
            return
        if self._waiting is not None:
            if not self._state.waiting_for_ui:
                logging.getLogger(__name__).warning("DRPD capture polling paused by GUI backpressure")
                self._metrics = replace(self._metrics, backpressure_count=self._metrics.backpressure_count + 1)
            self._publish(waiting_for_ui=True)
            return
        self._capture.drain_capture_queue()

    @Slot(int)
    def _queue_count(self, count: int) -> None:
        self._publish(queue=count, peak_queue=max(count, self._state.peak_queue), last_communication=self._now())

    @Slot(object)
    def _receive(self, record) -> None:
        received = monotonic_ns()
        received_at = datetime.now(timezone.utc)
        started = perf_counter_ns()
        self._session_index += 1
        event = self._analysis.consume(self._metrics.received + 1, record, "real",
                                       self._session_id, self._session_index)
        duration = perf_counter_ns() - started
        self._batch.append(replace(event, received_monotonic_ns=received, received_at=received_at))
        self._metrics = replace(
            self._metrics,
            received=event.index,
            analysis_errors=self._metrics.analysis_errors + any(d.code == "analysis_error" for d in event.diagnostics),
            analysis_ns=self._metrics.analysis_ns + duration,
            crc_unavailable=self._metrics.crc_unavailable + (event.crc == "unavailable"),
            pending=len(self._batch),
            peak_pending=max(self._metrics.peak_pending, len(self._batch)),
        )
        if self._disk_failed:
            return
        try:
            self._journal.append(record, "real")
        except OSError as exc:
            self._journal_failed(exc)
        else:
            self.sink_capabilities.observe(event)

    def _journal_failed(self, exc: OSError) -> None:
        self._disk_failed = True
        self._metrics = replace(self._metrics, journal_errors=self._metrics.journal_errors + 1)
        self._error(f"捕获写入失败，已停止读取；已落盘部分仍可保存：{exc}")
        if self._state.capture == "draining":
            self._stopped()
        else:
            self.stop()

    def _deliver(self) -> None:
        if not self._batch:
            return
        if not self._disk_failed:
            try:
                snapshot = self._journal.flush()
                self._metrics = replace(self._metrics, archived=snapshot.count)
            except OSError as exc:
                self._journal_failed(exc)
        events = tuple(self._batch)
        self._batch.clear()
        self._index(lambda db: db.add(events))
        if self._csv is not None:
            try:
                self._csv.writerows((event.session_id, event.session_index, event.timestamp_us,
                                     event.sender, event.receiver, event.sop, event.message_name,
                                     event.crc, event.event_type) for event in events)
                self._csv_file.flush()
            except OSError as exc:
                self.history_error.emit(f"实时 CSV 写入失败：{exc}")
                self.stop_stream()
        self._token += 1
        self._waiting = self._token
        last = events[-1]
        self._publish(count=last.index, crc_errors=self._state.crc_errors + sum(e.crc == "invalid" for e in events),
                      diagnostic_count=self._state.diagnostic_count + sum(len(e.diagnostics) for e in events),
                      last_communication=self._now(), epr_observed=last.epr_observed, epr_pdo_count=last.epr_pdo_count)
        self.batch_ready.emit(events, self._token)

    @Slot(int)
    def _drain_finished(self, count: int) -> None:
        self._deliver()
        if self._state.capture != "draining":
            return
        if self._disk_failed:
            self._stopped()
        elif count == 0 and self._state.queue == 0 and self._waiting is None:
            # Poll again after acknowledgement if delivery queued a final batch.
            self._stopped(drained=True)

    @Slot(int)
    def acknowledge(self, token: int) -> None:
        if token == self._waiting:
            self._waiting = None
            self._metrics = replace(self._metrics, pending=0)
            self._publish(waiting_for_ui=False)

    @Slot()
    def snapshot(self) -> None:
        snapshot = None
        if self._journal is not None:
            if not self._disk_failed:
                try:
                    snapshot = self._journal.flush()
                    self._metrics = replace(self._metrics, archived=snapshot.count)
                    self._publish()
                except OSError as exc:
                    self._journal_failed(exc)
            snapshot = CaptureSnapshot(self._path, self._journal.size, self._journal.committed_count)
        self.snapshot_ready.emit(snapshot)

    @Slot()
    def clear_capture(self) -> None:
        if self._state.capture != "idle":
            return
        self._close_journal()
        self._disk_failed = False
        self._interrupted_capture = None
        self._metrics = CaptureMetrics()
        self._waiting = None
        self._analysis.reset()
        self._publish(count=0, crc_errors=0, diagnostic_count=0, peak_queue=0, epr_observed=False, epr_pdo_count=0,
                      capture_session_id="", capture_drained=False, capture_owner="", waiting_for_ui=False,
                      recovered_capture_session_id="", capture_recovery_pending=False, error="")
        self.capture_cleared.emit()

    @Slot()
    def disconnect_port(self) -> None:
        if not self._transport.is_open:
            self._disconnected()
            return
        self._disconnecting = True
        self._publish(connection="disconnecting")
        self.sink_capabilities.clear()
        self.source_inquiry.clear()
        if self._state.capture == "idle":
            self._transport.close()
        else:
            self.stop()

    def _error(self, error) -> None:
        message = str(error)
        self._publish(error=message)
        self.error.emit(message)

    def _connection_error(self, error) -> None:
        self._error(error)
        self._publish(connection="error")
        self._transport.close()

    def _capture_switch_error(self, error) -> None:
        self._error(error)
        self._stopped()

    @Slot(str)
    def _capture_error(self, error: str) -> None:
        self._metrics = replace(self._metrics, capture_read_errors=self._metrics.capture_read_errors + 1)
        self._deliver()
        self._error(error)
        if self._state.capture == "draining":
            self._stopped()
        else:
            self.stop()

    @Slot()
    def _disconnected(self) -> None:
        self._timer.stop()
        self.telemetry.disconnect()
        self.sink_capabilities.clear()
        self.source_inquiry.clear()
        before = self._state.connection
        if self._state.capture != "idle" and not self._closing:
            self._interrupted_capture = (self._state.identity, self._session_id, self._state.capture_owner)
        self._recovering_capture = False
        self._deliver()
        self.stop_stream()
        if self._state.capture != "idle":
            self._index(lambda db: db.finish(self._session_id))
        self._waiting = None
        self._metrics = replace(self._metrics, pending=0)
        expected = self._disconnecting or self._closing or before == "error"
        if not expected and before in ("connected", "connecting") and not self._state.error:
            self._error("DRPD 串口已断开")
        self._disconnecting = False
        self._analysis.reset()
        self._publish(connection="disconnected" if expected and before != "error" else "error",
                      port="", capture="idle", device_capture=None, queue=None, waiting_for_ui=False, sink_state="",
                      capture_session_id="", capture_drained=False, capture_owner="",
                      recovered_capture_session_id="", capture_recovery_pending=False,
                      identity="", firmware="", role="", attach="", role_changing=False,
                      cycle_ns=None, epr_config="", firmware_epr_count=None,
                      epr_observed=False, epr_pdo_count=0)
        if self._closing:
            self._close_journal()
            if self._history is not None:
                self._history.close()
            self.finished.emit()

    @Slot(object)
    def _telemetry_status(self, state):
        role = state.role
        if role is None or self._state.connection != "connected" or self._state.role_changing:
            return
        if role.role == "SINK":
            self._publish(role=role.role, attach=role.attach)
        else:
            self._publish(role=role.role, attach=role.attach, sink_state="", epr_config="", firmware_epr_count=None)

    @Slot(object)
    def _sample(self, sample):
        self._publish(last_communication=sample.received_at.astimezone().strftime("%H:%M:%S"))
        if self._state.capture == "running" and self._session_id:
            if self._last_sample_us is not None and sample.timestamp_us < self._last_sample_us:
                self._error("设备时钟已重置，已停止当前捕获")
                self.stop()
                return
            self._last_sample_us = sample.timestamp_us
            self._index(lambda db: db.add_sample(self._session_id, sample))
            self.session_sample.emit(self._session_id, sample)

    def _index(self, operation):
        if not self._indexing:
            return
        try:
            if self._history is None:
                self._history = LogService(self._log_path)
            operation(self._history)
        except Exception as exc:
            self._indexing = False
            self.history_error.emit(f"历史日志写入失败：{exc}")

    @Slot(object)
    def start_stream(self, path: Path):
        if self._csv_file is not None:
            return
        try:
            self._csv_file = path.open("x", newline="", encoding="utf-8-sig")
            self._csv = csv.writer(self._csv_file)
            self._csv.writerow(("Session", "Frame", "Timestamp µs", "Sender", "Receiver",
                                "SOP", "Message", "CRC", "Event"))
            self._csv_file.flush()
            self.stream_changed.emit(str(path))
        except OSError as exc:
            self.history_error.emit(f"无法启动实时 CSV：{exc}")
            self.stop_stream()

    @Slot()
    def stop_stream(self):
        file, self._csv_file = self._csv_file, None
        self._csv = None
        if file is not None:
            try:
                file.close()
            except OSError as exc:
                self.history_error.emit(f"无法关闭实时 CSV：{exc}")
            self.stream_changed.emit("")

    def _close_journal(self) -> None:
        journal, self._journal = self._journal, None
        if journal is not None:
            try:
                journal.close()
            except OSError as exc:
                self._metrics = replace(self._metrics, journal_errors=self._metrics.journal_errors + 1)
                self._error(f"关闭捕获文件失败：{exc}")

    @Slot()
    def shutdown(self) -> None:
        self._closing = True
        self.disconnect_port()
