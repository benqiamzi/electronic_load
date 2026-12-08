from collections import deque
from dataclasses import asdict
import json
from math import isfinite
from time import monotonic_ns
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, Signal

from .automation_journal import AutomationJournal
from .automation_plan import ACTION_LABELS, SPR_LOAD_SETTLE_S, AutomationPlan, spr_requests
from .inquiry_readback import decode_readback
from .integrated_test_store import json_text, utc_now


SOURCES = ("electronic_load", "drpd")
NANOSECONDS = 1_000_000_000
WATCHDOG_RENEWAL_NS = 350_000_000


class InstrumentAccess(QObject):
    reply = Signal(str, object, str)
    independent_cutoff_verified = False
    simulated = False

    def __init__(self, capture, parent):
        super().__init__(parent)
        self.load, self.drpd = capture.load, capture.drpd
        self.load.automation_reply.connect(self.reply)
        self.drpd.automation_reply.connect(self.reply)

    def guard(self, active):
        self.load.set_automation_guard(active)
        self.drpd.automation_guard.emit(active)

    def request(self, token, operation, parameters):
        if operation == "load_state":
            self.load.read_automation_state(token, watched_input=parameters.get("watched_input", False))
        elif operation in ("read_contract", "source_capabilities"):
            action = "read_contract_before_enable" if parameters.get("wait_for_ready") else operation
            self.drpd.automation_query.emit(token, action)
        elif operation in ("prepare_spr", "read_spr_pdos", "cancel_spr"):
            self.drpd.automation_query.emit(token, operation)
        elif operation == "request_spr_pdo":
            self.drpd.automation_spr_request.emit(token, parameters["request"])
        elif operation == "set_current":
            self.load.automation_set_current(token, parameters["amps"])
        elif operation == "set_input":
            if parameters["enabled"]:
                self.load.automation_watchdog(token, start=True)
            else:
                self.load.automation_input_off(token)
        elif operation == "renew_input_watchdog":
            self.load.automation_watchdog(token, start=False)


class AutomationRunner(QObject):
    changed = Signal()
    finished = Signal()
    finished_report = Signal(object)

    def __init__(self, capture, parent=None, *, access=None, journal_factory=AutomationJournal):
        super().__init__(parent)
        self.capture = capture
        self.access = access if access is not None else InstrumentAccess(capture, self)
        self.journal_factory = journal_factory
        self.state = "IDLE"
        self.status = "请选择方案"
        self.outcome = ""
        self.reason = ""
        self.shutdown = "未确认"
        self.report_path = None
        self.report_error = ""
        self.acceptance_status = ""
        self.plan = None
        self.run_id = ""
        self.timer = QTimer(self, interval=50)
        self.timer.timeout.connect(self._tick)
        self.access.reply.connect(self._reply)
        capture.changed.connect(self.changed)
        capture.recorded_measurement.connect(self._sample)
        capture.drpd.batch_ready.connect(self._protocol_batch)
        capture.load.input_state_updated.connect(self._input_changed)

    @property
    def active(self):
        return self.state != "IDLE"

    @property
    def can_start(self):
        return not self.active and self.capture.can_start

    @property
    def can_cancel(self):
        return (self.state in ("PREPARING", "PREFLIGHT", "STARTING_CAPTURE", "RUNNING")
                or (self.state == "DISARMING" and self.shutdown_callback is not None))

    def start(self, plan: AutomationPlan):
        if not self.can_start:
            return False
        self.plan = AutomationPlan.parse(json.loads(plan.canonical))
        self.run_id = uuid4().hex
        self.origin = monotonic_ns()
        self.sequence = 0
        self.step_index = -1
        self.pending = None
        self.deadline = self.origin + 8 * NANOSECONDS
        self.session_id = ""
        self.capture_id = ""
        self.outcome, self.reason, self.shutdown = "", "", "未确认"
        self.report_path, self.report_error = None, ""
        self.acceptance_status = ""
        self.latest = {}
        self.intervals = {source: deque(maxlen=512) for source in SOURCES}
        self.wire_events = deque(maxlen=512)
        self.readback = None
        self.spr_points = deque()
        self.spr_target = None
        self.spr_passed = 0
        self.spr_evidence = None
        self.spr_measure_from_ns = None
        self.spr_pending_loads = deque()
        self.spr_load_amps = None
        self.spr_loads_passed = 0
        self.initial_input_off = False
        self.input_expected = False
        self.current = 0.0
        self.max_on_deadline = None
        self.watchdog_due_ns = None
        self.watchdog_token = None
        self.off_readback_ns = None
        self.shutdown_callback = None
        self.first_fault = ""
        state = self.capture.drpd_state
        header = {
            "plan": json.loads(self.plan.canonical), "plan_sha256": self.plan.digest,
            "simulated": self.access.simulated,
            "devices": {
                "electronic_load": {"identity": self.capture.load_identity, "port": self.capture.load.transport.port_name},
                "drpd": {"identity": state.identity, "firmware_version": state.firmware, "port": state.port},
            },
            "calibration": {"load_current_display_gain": self.capture.load_current_gain, "measurements": "raw_device_values"},
        }
        self.journal = self.journal_factory(self.capture.store_path, self.run_id, header, utc_now())
        self.access.guard(True)
        self._set_state("PREPARING", "正在建立运行记录")
        self.journal.start()
        self.timer.start()
        return True

    def cancel(self):
        if self.can_cancel:
            self._stop("CANCELLED", "操作者取消运行")

    def _set_state(self, state, label):
        self.state, self.status = state, label
        self.changed.emit()

    def _record(self, kind, payload):
        self.sequence += 1
        self.journal.submit((self.run_id, self.sequence, monotonic_ns() - self.origin, utc_now(), kind, json_text(payload)))

    def _request(self, operation, handler, parameters=None):
        token = f"{self.run_id}/{self.sequence + 1}"
        parameters = parameters or {}
        context = {"step_id": self.plan.steps[self.step_index].id if self.state == "RUNNING" else None,
                   "token": token, "operation": operation}
        self.pending = (context, handler)
        logged = {"request": asdict(parameters["request"])} if operation == "request_spr_pdo" else parameters
        self._record("request", {**context, "parameters": logged})
        self.access.request(token, operation, parameters)

    def _reply(self, token, payload, error):
        if not self.active:
            return
        if token == self.watchdog_token:
            self.watchdog_token = None
            if self.state == "RUNNING" and self.input_expected and error:
                self._stop("FAILED", error)
            return
        if self.pending is None or token != self.pending[0]["token"]:
            return
        context, handler = self.pending
        self.pending = None
        if monotonic_ns() >= self.deadline:
            error = error or "收到读回时已超过步骤时限"
        if context["operation"] == "source_capabilities" and payload is not None:
            evidence = {"status": asdict(payload.status) if payload.status else None, "message": payload.message,
                        "raw_hex": (payload.payload or b"").hex(), "capture_id": payload.capture_session,
                        "from_us": payload.started_us, "to_us": payload.received_us}
        elif context["operation"] == "read_spr_pdos" and payload is not None:
            evidence = [asdict(pdo) for pdo in payload]
        else:
            evidence = payload
        self._record("reply", {**context, "value": evidence, "error": error})
        if error:
            if self.state == "DISARMING":
                self._unconfirmed_shutdown(error)
            else:
                self._stop("FAILED", error)
            return
        handler(payload)

    def _load_preflight(self, values):
        state = self.capture.drpd_state
        plan = self.plan
        protection = values["protection"]
        diagnostics = values["diagnostics"].split(",")
        temperature_valid = diagnostics[3:4] == ["1"]
        measurement_age_ms = diagnostics[5] if len(diagnostics) == 6 else ""
        voltage_current_valid = (diagnostics[:2] == ["1", "1"] and measurement_age_ms.isdecimal()
                                 and int(measurement_age_ms) <= 100)
        self.initial_input_off = values["input_enabled"] is False
        watchdog_timeout_ms = values.get("input_watchdog", {}).get("timeout_ms", 0)
        cutoff = (self.access.independent_cutoff_verified if self.access.simulated
                  else 1000 <= watchdog_timeout_ms <= 1500)
        self._record("preflight", {**values, "temperature_valid": temperature_valid,
                                   "voltage_current_valid": voltage_current_valid,
                                   "local_cutoff_available": cutoff, "pd_role": state.role,
                                   "pd_attach": state.attach, "pd_policy_state": state.sink_state})
        if plan.load_model not in self.capture.load_identity.split(",") or plan.drpd_model not in state.identity.split(","):
            self._stop("FAILED", "设备身份与方案不匹配")
        elif not self.initial_input_off:
            self._stop("FAILED", "输入原先处于开启状态，请手动关闭后重新预检")
        elif not voltage_current_valid:
            self._stop("FAILED", "负载电压或电流采样无效")
        elif values["status"]["state"] != "DISABLED" or values["status"]["fault"] != "NONE":
            self._stop("FAILED", "电子负载未处于无故障待机状态")
        elif any(plan.limits[key] > protection[key] for key in ("voltage_v", "current_a", "power_w")):
            self._stop("FAILED", "方案超过固件保护阈值")
        elif plan.uses_load and not cutoff:
            self._stop("FAILED", "带载准入未通过，未读到可用的独立失联关断")
        elif plan.mode == "cc" and not self.access.simulated and not plan.fits_low_power_bench():
            self._stop("FAILED", "实机带载仅开放固定 5 V、50–100 mA、每次最多 6 秒的台架方案")
        elif plan.mode == "cc" and self.access.simulated and (not temperature_valid or not protection["temperature_enabled"]):
            self._stop("FAILED", "仿真温度保护条件不满足")
        elif plan.uses_load and (values["channel"] not in ("A", "B", "BOTH") or values["dac_mode"] != "AUTO"
                                 or plan.limits["current_a"] > values["maximum_current_a"]):
            self._stop("FAILED", "电子负载恒流模式、通道或电流限值不满足方案")
        elif plan.sweeps_spr:
            self._request("prepare_spr", self._spr_prepared)
        else:
            self._request("read_contract", self._preflight_contract)

    def _spr_prepared(self, values):
        self._record("preflight", values)
        self._request("read_contract", self._preflight_contract, {"wait_for_ready": True})

    def _contract_valid(self, actual):
        expected = self.plan.contract
        valid = (actual["kind"] == "FIXED" and actual["voltage_v"] == expected["voltage_v"]
                 and actual["current_a"] >= expected["minimum_current_a"])
        if not valid:
            self._stop("FAILED", f"固定 PD 合约不符，实际 {actual['kind']} {actual['voltage_v']:g} V / "
                       f"{actual['current_a']:g} A，方案要求 {expected['voltage_v']:g} V / "
                       f"至少 {expected['minimum_current_a']:g} A")
        return valid

    def _preflight_contract(self, values):
        if self._contract_valid(values):
            self._record("preflight", {"contract": values})

    def _start_capture(self, now):
        self.deadline = now + 15 * NANOSECONDS
        self._set_state("STARTING_CAPTURE", "等待 DRPD 捕获启动")
        self.capture.start(self.plan.name)
        if not self.capture.active:
            self._stop("FAILED", "综合记录无法启动")
            return
        self.session_id = self.capture.session_id
        self._record("capture", {"session_id": self.session_id})

    def _next_step(self):
        self.step_index += 1
        if self.step_index == len(self.plan.steps):
            self._stop("PASSED", "")
            return
        step = self.plan.steps[self.step_index]
        self.step_start = monotonic_ns()
        self.deadline = self.step_start + int(step.timeout_s * NANOSECONDS)
        self.step_status_check = self.step_start + 4 * NANOSECONDS
        self._set_state("RUNNING", f"{self.step_index + 1}/{len(self.plan.steps)}  {ACTION_LABELS[step.action]}")
        self._record("step", {"id": step.id, "state": "STARTED", "action": step.action})
        if step.action == "read_contract":
            self._request(step.action, self._complete_contract)
        elif step.action == "source_capabilities":
            self.wire_events.clear()
            self.readback = None
            self._request(step.action, self._read_source_capabilities)
        elif step.action == "measure":
            for interval in self.intervals.values():
                interval.clear()
        elif step.action == "spr_sweep":
            self.spr_sweep_deadline = self.deadline
            self._request("read_spr_pdos", self._plan_spr_sweep)
        elif step.action == "set_current":
            self._set_current(step.parameters["amps"], self._complete_step)
        elif step.parameters["enabled"]:
            self._request("read_contract", self._enable_input, {"wait_for_ready": True})
        else:
            self._begin_shutdown(self._complete_step, timeout_s=step.timeout_s)

    def _complete_step(self, evidence):
        self._record("step", {"id": self.plan.steps[self.step_index].id, "state": "PASSED", "evidence": evidence})
        self._next_step()

    def _complete_contract(self, values):
        if self._contract_valid(values):
            self._complete_step(values)

    def _read_source_capabilities(self, result):
        if result.status is None or result.status.outcome != "RESPONSE" or not result.payload:
            self._stop("FAILED", result.message or "未收到源能力的有效回读")
            return
        readback = decode_readback(result)
        if not readback.correlatable or readback.diagnostics or result.capture_session != self.capture_id:
            self._stop("FAILED", "源能力回读无法关联本次 DRPD 捕获")
            return
        self.readback = readback

    def _plan_spr_sweep(self, pdos):
        targets, skipped = spr_requests(pdos)
        self._record("spr_plan", {"targets": [asdict(request) for request in targets],
                                  "load_targets": [{"request": asdict(request), "amps": self.plan.spr_load_points(request)}
                                                   for request in targets if self.plan.spr_load_points(request)],
                                  "skipped": [asdict(pdo) for pdo in skipped]})
        restore = next((request for request in targets if request.pdo.kind == "FIXED" and request.voltage_mv == 5000), None)
        if restore is None or any(request.voltage_mv > self.plan.limits["voltage_v"] * 1000 for request in targets):
            self._stop("FAILED", "源端没有可恢复的固定 5 V 档位，或计划超出空载电压限制")
            return
        if self.plan.uses_load and not any(self.plan.spr_load_points(request) for request in targets):
            self._stop("FAILED", "源端没有符合 5 V 台架电流范围的带载点")
            return
        self.spr_points.extend((request, False) for request in targets)
        if targets[-1] != restore:
            self.spr_points.append((restore, True))
        self._next_spr_point()

    def _next_spr_point(self):
        if not self.spr_points:
            self.spr_target = None
            self.spr_evidence = None
            self.spr_measure_from_ns = None
            evidence = {"passed_points": self.spr_passed, "passed_load_points": self.spr_loads_passed,
                        "restored_fixed_5v": True}
            if self.plan.uses_load:
                self._set_current(0.0, lambda _values: self._complete_step(evidence))
            else:
                self._complete_step(evidence)
            return
        self.spr_target, self.spr_restoring = self.spr_points.popleft()
        self.spr_evidence = None
        self.spr_measure_from_ns = None
        self.deadline = min(self.spr_sweep_deadline, monotonic_ns() + 10 * NANOSECONDS)
        pdo = self.spr_target.pdo
        self._set_state("RUNNING", f"{pdo.kind} 档位 {pdo.position} · {self.spr_target.voltage_mv / 1000:g} V")
        self._request("set_input", self._spr_confirm_off, {"enabled": False})

    def _spr_confirm_off(self, values):
        measured = self.latest.get("electronic_load")
        if (values["input_enabled"] is not False or measured is None
                or monotonic_ns() - measured["received_ns"] > self._max_age()
                or abs(measured["current_a"]) > self.plan.limits["off_current_a"]):
            self._stop("FAILED", "无法确认换档前负载关闭且电流为零")
            return
        self._request("request_spr_pdo", self._spr_negotiated, {"request": self.spr_target})

    def _spr_negotiated(self, values):
        if not values["verified"] or values["capture_id"] != self.capture_id:
            self._stop("FAILED", "无法关联本次 SPR 请求的报文证据")
            return
        self.spr_evidence = values
        self._start_spr_measurement()

    def _start_spr_measurement(self, *, settle_s=0):
        for interval in self.intervals.values():
            interval.clear()
        self.spr_measure_from_ns = monotonic_ns() + int(settle_s * NANOSECONDS)

    def _spr_check_samples(self, now):
        if self.pending is None and self.spr_measure_from_ns is not None and self._window_ready(now):
            self._request("read_contract", self._spr_finish_point)

    def _spr_contract_valid(self, values):
        if self.first_fault:
            self._stop("FAILED", self.first_fault)
            return False
        request = self.spr_target
        if (values["kind"], round(values["voltage_v"] * 1000), round(values["current_a"] * 1000)) != (
            request.pdo.kind, request.voltage_mv, request.current_ma,
        ):
            self._stop("FAILED", "SPR 测试期间 PD 合约已变化")
            return False
        return True

    def _spr_finish_point(self, values):
        if not self._spr_contract_valid(values) or not self._window_ready(monotonic_ns()):
            return
        request = asdict(self.spr_target)
        samples = {source: list(interval) for source, interval in self.intervals.items()}
        if self.spr_load_amps is not None:
            evidence = {"request": request, "contract": values, "setpoint_a": self.current,
                        "protocol": self.spr_evidence, "samples": samples}
            self._begin_shutdown(lambda shutdown: self._spr_load_closed(evidence, shutdown))
            return
        payload = {"request": request, "restore": self.spr_restoring, "protocol": self.spr_evidence,
                   "contract": values, "samples": samples}
        if self.plan.uses_load and not self.spr_restoring:
            self.spr_pending_loads.extend(self.plan.spr_load_points(self.spr_target))
            payload["planned_load_points_a"] = list(self.spr_pending_loads)
        self._record("spr_point", payload)
        self.spr_passed += not self.spr_restoring
        self._next_spr_load()

    def _next_spr_load(self):
        if not self.spr_pending_loads:
            self.spr_load_amps = None
            self._next_spr_point()
            return
        self.spr_load_amps = self.spr_pending_loads.popleft()
        self.spr_measure_from_ns = None
        self.deadline = min(self.spr_sweep_deadline, monotonic_ns() + 8 * NANOSECONDS)
        pdo = self.spr_target.pdo
        self._set_state("RUNNING", f"{pdo.kind} 档位 {pdo.position} · 5 V / {self.spr_load_amps * 1000:g} mA")
        self._set_current(self.spr_load_amps, self._spr_confirm_load_contract)

    def _spr_confirm_load_contract(self, _values):
        self._request("read_contract", self._spr_enable_load, {"wait_for_ready": True})

    def _spr_enable_load(self, values):
        if not self._spr_contract_valid(values):
            return
        if (not self._both_fresh(monotonic_ns()) or self.spr_target.voltage_mv != 5000
                or any(not 4.7 <= sample["voltage_v"] <= 5.3
                       or abs(sample["current_a"]) > self.plan.limits["off_current_a"] for sample in self.latest.values())):
            self._stop("FAILED", "带载前未确认两路 VBUS 及待机电流处于 5 V 台架范围")
            return
        self._enable_watched_input(lambda _values: self._start_spr_measurement(settle_s=SPR_LOAD_SETTLE_S))

    def _spr_load_closed(self, evidence, shutdown):
        self._record("spr_load_point", {**evidence, "shutdown": shutdown})
        self.spr_loads_passed += 1
        self._next_spr_load()

    def _protocol_batch(self, batch, _token):
        if self.state != "RUNNING":
            return
        action = self.plan.steps[self.step_index].action
        if action == "source_capabilities":
            self.wire_events.extend(event for event in batch if event.record is not None and event.session_index
                                    and event.session_id == self.capture_id and event.message_name == "Source_Capabilities"
                                    and (event.received_monotonic_ns or monotonic_ns()) >= self.step_start)
        elif action == "spr_sweep" and self.spr_evidence is not None:
            last_frame = self.spr_evidence["frames"][-1][1]
            for event in batch:
                if (event.session_id == self.capture_id and event.session_index > last_frame
                        and (event.message_name in ("Soft_Reset", "Hard Reset") or event.event_type == "Detach")):
                    self.first_fault = f"SPR 测试期间检测到 {event.event_type or event.message_name}"
                    break

    def _find_wire_evidence(self):
        if self.readback is None:
            return
        for event in self.wire_events:
            if self.readback.matches(event):
                self._complete_step({"drpd_session_id": event.session_id, "frame": event.session_index,
                                     "device_timestamp_us": event.timestamp_us, "message": event.message_name,
                                     "firmware_request_id": self.readback.result.status.request_id})
                return

    def _set_current(self, amps, completed):
        def readback(values):
            if abs(values["amps"] - amps) > 0.00005:
                self._stop("FAILED", "设流读回与请求不同")
                return
            self.current = values["amps"]
            completed(values)

        self._request("set_current", readback, {"amps": amps})

    def _enable_input(self, values):
        if self._contract_valid(values):
            self._enable_watched_input(self._complete_step)

    def _enable_watched_input(self, completed):
        def readback(values):
            if values["input_enabled"] is not True:
                self._stop("FAILED", "输入启用读回与请求不同")
                return
            if not self.access.simulated:
                self.watchdog_due_ns = monotonic_ns()
            completed(values)

        self.input_expected = True
        self.max_on_deadline = monotonic_ns() + int(self.plan.limits["max_on_s"] * NANOSECONDS)
        self._request("set_input", readback, {"enabled": True})

    def _input_changed(self, enabled):
        if self.state in ("PREFLIGHT", "STARTING_CAPTURE", "RUNNING") and self.initial_input_off:
            if self.input_expected and self.pending and self.pending[0]["operation"] == "set_input":
                return  # The in-flight enable will check a new INP? readback.
            if enabled != self.input_expected:
                self.first_fault = "电子负载输入状态意外变化"

    def _sample(self, source, sample, stamp, sequence):
        if not self.active:
            return
        if source == "drpd":
            voltage, current = sample.voltage, sample.current
            power = voltage * current
        else:
            voltage, current, power = sample.voltage_v, sample.current_a, sample.power_w
        if not all(isfinite(value) for value in (voltage, current, power)):
            return
        previous = self.latest.get(source)
        if stamp < self.origin or (previous and stamp <= previous["received_ns"]):
            return
        data = {"received_ns": stamp, "sequence": sequence, "voltage_v": voltage, "current_a": current, "power_w": power}
        self.latest[source] = data
        if self.state != "RUNNING":
            return
        limits = self.plan.limits
        if abs(voltage) > limits["voltage_v"] or abs(current) > limits["current_a"] or abs(power) > limits["power_w"]:
            self.first_fault = self.first_fault or f"{source} 采样超过方案限值"
        elif not self.input_expected and abs(current) > limits["off_current_a"]:
            self.first_fault = self.first_fault or f"{source} 电流超过待机限值"
        elif self.spr_load_amps is not None and self.input_expected and not 4.7 <= voltage <= 5.5:
            self.first_fault = self.first_fault or f"{source} 带载电压超出 5 V 台架范围"
        step = self.plan.steps[self.step_index]
        if step.action == "spr_sweep":
            if self.spr_measure_from_ns is None or stamp < self.spr_measure_from_ns:
                return
            target_voltage = self.spr_target.voltage_mv / 1000
        elif step.action == "measure":
            target_voltage = self.plan.contract["voltage_v"]
        else:
            return
        if stamp < self.step_start or sequence is None:
            return
        expected = step.parameters
        target_current = self.current if self.input_expected else 0.0
        voltage_tolerance = expected["voltage_tolerance_v"]
        if self.input_expected and self.spr_load_amps is not None:
            voltage_tolerance = min(voltage_tolerance, 0.3)
        current_tolerance = (expected["load_current_tolerance_a"]
                             if self.input_expected and self.spr_load_amps is not None else expected["current_tolerance_a"])
        # The separate DRPD and load paths both observe VBUS. Only the load
        # current monitor is in the electronic load's discharge path.
        check_setpoint = source == "electronic_load" or self.access.simulated
        if (abs(voltage - target_voltage) > voltage_tolerance
                or (check_setpoint and abs(current - target_current) > current_tolerance)
                or (not self.input_expected and abs(current) > limits["off_current_a"])):
            self.intervals[source].clear()
            return
        self.intervals[source].append(data)

    def _window_ready(self, now):
        params = self.plan.steps[self.step_index].parameters
        return all(len(interval) >= params["samples"]
                   and interval[-1]["received_ns"] - interval[0]["received_ns"] >= int(params["window_s"] * NANOSECONDS)
                   and now - interval[-1]["received_ns"] <= self._max_age() for interval in self.intervals.values())

    def _check_measurement(self, now):
        if self._window_ready(now):
            if self.pending is None:
                self._request("read_contract", self._confirm_measurement_contract)
            return
        if self.pending is None and now >= self.step_status_check:
            self.step_status_check = now + 4 * NANOSECONDS
            self._request("read_contract", self._contract_valid)

    def _confirm_measurement_contract(self, values):
        if not self._contract_valid(values):
            return
        if self._window_ready(monotonic_ns()):
            self._complete_step({"session_id": self.session_id, "contract": values,
                                 "samples": {source: list(interval) for source, interval in self.intervals.items()}})

    def _max_age(self):
        return int(self.plan.limits["max_age_s"] * NANOSECONDS)

    def _both_fresh(self, now):
        return all(source in self.latest and now - self.latest[source]["received_ns"] <= self._max_age() for source in SOURCES)

    def _stop(self, outcome, reason):
        if reason:
            if self.plan.sweeps_spr:
                self.access.request(f"{self.run_id}/cancel", "cancel_spr", {})
            if self.state == "RUNNING" and 0 <= self.step_index < len(self.plan.steps):
                self._record("step", {"id": self.plan.steps[self.step_index].id, "state": outcome, "reason": reason})
            self._record("failure", {"reason": reason, "latest": self.latest, "limits": self.plan.limits})
        self.outcome, self.reason = outcome, reason
        self.pending = None
        if self.initial_input_off:
            self._begin_shutdown()
        else:
            self._drain()

    def _begin_shutdown(self, completed=None, *, timeout_s=5):
        self.shutdown_callback = completed
        self.off_readback_ns = None
        self.input_expected = False
        self.watchdog_due_ns = None
        self.watchdog_token = None
        self.deadline = monotonic_ns() + int(timeout_s * NANOSECONDS)
        self._set_state("DISARMING", "核对输入关闭及回零电流")
        self._request("set_input", self._off_readback, {"enabled": False})

    def _off_readback(self, values):
        if values["input_enabled"] is False:
            self.off_readback_ns = monotonic_ns()
        else:
            self._unconfirmed_shutdown("输入关闭读回仍为开启")

    def _check_shutdown(self):
        load = self.latest.get("electronic_load")
        if self.off_readback_ns is None or load is None or load["received_ns"] < self.off_readback_ns:
            return
        if abs(load["current_a"]) > self.plan.limits["off_current_a"] or monotonic_ns() - load["received_ns"] > self._max_age():
            return
        if self.shutdown_callback is not None and self.spr_load_amps is not None:
            if self.capture.drpd_state.connection != "connected":
                self._stop("FAILED", "关断后 DRPD 已断开，停止后续恒流点")
                return
            peer = self.latest.get("drpd")
            if (self.capture.load_status is None or self.capture.load_status.state != "DISABLED"
                    or peer is None or peer["received_ns"] < self.off_readback_ns
                    or monotonic_ns() - peer["received_ns"] > self._max_age()
                    or abs(peer["current_a"]) > self.plan.limits["off_current_a"]):
                return
        evidence = {"input_enabled": False, "measurement": load, "threshold_a": self.plan.limits["off_current_a"]}
        self.shutdown = "已确认关闭"
        self.max_on_deadline = None
        self._record("shutdown", {**evidence, "state": self.shutdown})
        completed, self.shutdown_callback = self.shutdown_callback, None
        if completed:
            completed(evidence)
        else:
            self._drain()

    def _unconfirmed_shutdown(self, error):
        self.pending = None
        self.shutdown = "未确认"
        self.outcome = "FAILED"
        self.reason = " / ".join(filter(None, (self.reason, error)))
        self._record("shutdown", {"state": self.shutdown, "reason": error, "latest": self.latest.get("electronic_load")})
        self._drain()

    def _drain(self):
        self.deadline = monotonic_ns() + 35 * NANOSECONDS
        self._set_state("DRAINING", "等待会话排空和归档")
        if self.session_id and self.capture.session_id == self.session_id:
            if self.capture.can_finish:
                self.capture.finish()
            elif self.capture.state == "PREPARING":
                self.capture.abort()

    def _publish(self):
        drpd = self.capture.drpd_state
        if self.capture_id:
            drained = (drpd.capture_session_id == self.capture_id and drpd.capture == "idle" and drpd.capture_drained
                       and drpd.device_capture is False)
            self._record("capture", {"session_id": self.session_id, "drpd_session_id": self.capture_id,
                                     "drained": drained, "device_capture": drpd.device_capture, "device_queue": drpd.queue})
        if self.session_id and self.capture.state != "FINALIZED":
            self.reason = " / ".join(filter(None, (self.reason, self.capture.progress.reason or "综合会话归档不完整")))
            if self.outcome != "CANCELLED":
                self.outcome = "FAILED"
        self._record("result", {"outcome": self.outcome, "reason": self.reason, "shutdown": self.shutdown})
        self.journal.finish(self.outcome, {"reason": self.reason, "shutdown": self.shutdown})
        self._set_state("PUBLISHING", "正在生成测试报告")

    def _tick(self):
        now = monotonic_ns()
        if self.state == "PUBLISHING":
            if self.journal.done.is_set():
                self.report_path = self.journal.report_path
                self.report_error = self.journal.report_error
                self.acceptance_status = self.journal.acceptance_status
                if self.journal.progress.reason:
                    self.outcome = "FAILED"
                    self.reason = self.journal.progress.reason
                self.timer.stop()
                self.access.guard(False)
                self._set_state("IDLE", f"{self.acceptance_status} · 输入{self.shutdown}")
                self.finished_report.emit(self.report_path)
                self.finished.emit()
            return
        if self.state == "DRAINING":
            drpd = self.capture.drpd_state
            draining_owned_capture = (self.session_id and drpd.capture_owner == self.session_id and drpd.capture != "idle")
            if not self.capture.active and (not draining_owned_capture or now >= self.deadline):
                self._publish()
            return
        if self.state == "DISARMING":
            if now >= self.deadline or not self.capture.load_connected:
                self._unconfirmed_shutdown("未在时限内取得关闭读回和待机电流，或电子负载已失联")
            elif self.max_on_deadline is not None and now >= self.max_on_deadline and self.off_readback_ns is None:
                self._unconfirmed_shutdown("已达输出时限，关断读回未取得")
            else:
                self._check_shutdown()
            return
        if self.journal.progress.reason:
            self._stop("FAILED", self.journal.progress.reason)
            return
        drpd = self.capture.drpd_state
        if not self.capture.load_connected or drpd.connection != "connected":
            self._stop("FAILED", "测试设备连接中断")
            return
        if now >= self.deadline:
            self._stop("FAILED", "等待步骤读回或连续有效样本超时")
            return
        if self.state == "PREPARING" and self.journal.ready.is_set():
            self._set_state("PREFLIGHT", "读回设备、保护、合约与待机状态")
            parameters = {"watched_input": True} if self.plan.uses_load and not self.access.simulated else None
            self._request("load_state", self._load_preflight, parameters)
        elif self.state == "PREFLIGHT" and self.pending is None and self._both_fresh(now):
            unsafe = any(abs(sample["current_a"]) > self.plan.limits["off_current_a"] for sample in self.latest.values())
            if unsafe or self.first_fault:
                self._stop("FAILED", self.first_fault or "预检电流超出待机范围")
            else:
                self._start_capture(now)
        elif self.state == "STARTING_CAPTURE":
            if self.capture.state == "FAILED":
                self._stop("FAILED", self.capture.progress.reason)
            elif self.capture.state == "RECORDING":
                self.capture_id = drpd.capture_session_id
                self._record("capture", {"session_id": self.session_id, "drpd_session_id": self.capture_id})
                self._next_step()
        elif self.state == "RUNNING":
            load_status = self.capture.load_status
            if self.first_fault or (load_status is not None and load_status.fault != "NONE"):
                self._stop("FAILED", self.first_fault or f"电子负载保护告警 {load_status.fault}")
            elif not self.input_expected and load_status is not None and load_status.state in ("RAMPING", "ENABLED"):
                self._stop("FAILED", "待机期间负载输出状态异常")
            elif (drpd.role != "SINK" or drpd.attach != "ATTACHED" or drpd.role_changing
                  or self.capture.state != "RECORDING" or drpd.capture_owner != self.session_id):
                self._stop("FAILED", self.capture.progress.reason or "DRPD 合约或本次捕获已中断")
            elif not self._both_fresh(now):
                self._stop("FAILED", "设备采样已过期")
            elif self.max_on_deadline is not None and now >= self.max_on_deadline:
                self._stop("FAILED", "达到批准的带载时限")
            else:
                if self.watchdog_due_ns is not None and now >= self.watchdog_due_ns and self.watchdog_token is None:
                    self.watchdog_token = f"{self.run_id}/watchdog/{now}"
                    self.watchdog_due_ns = now + WATCHDOG_RENEWAL_NS
                    self.access.request(self.watchdog_token, "renew_input_watchdog", {})
                if self.state != "RUNNING":
                    return
                if self.plan.steps[self.step_index].action == "source_capabilities":
                    self._find_wire_evidence()
                elif self.plan.steps[self.step_index].action == "measure":
                    self._check_measurement(now)
                elif self.plan.steps[self.step_index].action == "spr_sweep":
                    self._spr_check_samples(now)
