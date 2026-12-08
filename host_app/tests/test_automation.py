from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
from time import monotonic, monotonic_ns
from types import SimpleNamespace
import unittest

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from electronic_load_gui.services.automation_journal import _assessment, recent_runs
from electronic_load_gui.services.automation_plan import AutomationPlan
from electronic_load_gui.services.automation_runner import AutomationRunner
from electronic_load_gui.services.capture_service import DeviceState
from electronic_load_gui.services.integrated_test_store import SCHEMA, IntegratedTestStore
from electronic_load_gui.services.sink_capabilities import SourcePDO
from electronic_load_gui.services.source_inquiry import InquiryRequest, InquiryResult, InquiryStatus


EXAMPLES = Path(__file__).resolve().parents[1] / "electronic_load_gui" / "examples"


class SimulatedDevice(QObject):
    input_state_updated = Signal(bool)
    batch_ready = Signal(object, int)
    transport = SimpleNamespace(port_name="simulated")


class SimulatedCapture(QObject):
    changed = Signal()
    recorded_measurement = Signal(str, object, object, object)
    load_connected = True
    load_identity = "ElectronicLoad,EL-F411,0,simulation"
    load_current_gain = 1.02
    load_status = SimpleNamespace(state="DISABLED", fault="NONE")
    session_id = "simulation"
    progress = SimpleNamespace(reason="")

    def __init__(self, path):
        super().__init__()
        self.load, self.drpd = SimulatedDevice(self), SimulatedDevice(self)
        self.store_path = path
        self.state = "IDLE"
        self.drpd_state = DeviceState(connection="connected", role="SINK", attach="ATTACHED",
                                      sink_state="PE_SNK_READY", port="simulated", identity="MTA,Dr.PD,0,simulation",
                                      firmware="simulation", capture_owner=self.session_id, capture_session_id="wire")

    @property
    def active(self):
        return self.state == "RECORDING"

    @property
    def can_start(self):
        return not self.active

    @property
    def can_finish(self):
        return self.active

    def start(self, _name):
        self.state = "RECORDING"

    def finish(self):
        self.state = "FINALIZED"


class SimulatedAccess(QObject):
    reply = Signal(str, object, str)
    simulated = True
    independent_cutoff_verified = True

    def __init__(self, capture):
        super().__init__()
        self.capture = capture
        self.enabled = self.guarded = False
        self.amps = 0.
        self.actions = []
        self.sequence = 0
        self.invalid_telemetry = False
        self.stale_frame = False
        self.late_frame = False
        self.wrong_current = False
        self.defer_current = False
        self.hold_off = False
        self.watchdog_ms = 0
        self.reject_watchdog_renewal = False
        self.contract = {"kind": "FIXED", "voltage_v": 5., "current_a": 3.}
        self.loaded_voltage = None
        self.drpd_idle_delay_ms = 0
        self.drpd_idle_after_ns = 0
        self.ramp_ms = 0
        self.enabled_at_ns = 0
        self.timeout_reply = None
        self.timer = QTimer(self, interval=30)
        self.timer.timeout.connect(self.sample)
        self.timer.start()

    def guard(self, active):
        self.guarded = active

    def request(self, token, action, params):
        self.actions.append((action, params))
        if action == "load_state":
            value = {"input_enabled": False, "maximum_current_a": 6.5, "channel": "BOTH", "dac_mode": "AUTO",
                     "status": {"state": "DISABLED", "fault": "NONE"},
                     "diagnostics": f"1,1,1,{int(self.simulated)},0.02,7",
                     "protection": {"temperature_enabled": True, "temperature_c": 80.0,
                                    "voltage_v": 36.0, "current_a": 6.5, "power_w": 110.0}}
            if params.get("watched_input") and self.watchdog_ms:
                value["input_watchdog"] = {"timeout_ms": self.watchdog_ms, "trips": 0}
        elif action == "read_contract":
            value = self.contract
        elif action == "prepare_spr":
            value = {"epr_entry": "OFF"}
        elif action == "read_spr_pdos":
            value = (SourcePDO.parse(1, "FIXED,5,3,"), SourcePDO.parse(2, "SPR_PPS,5,21,5,"),
                     SourcePDO.parse(3, "BATTERY,5,12,20,"), SourcePDO.parse(4, "UNKNOWN,23,", allow_unknown=True))
        elif action == "request_spr_pdo":
            request = params["request"]
            self.contract = {"kind": request.pdo.kind, "voltage_v": request.voltage_mv / 1000,
                             "current_a": request.current_ma / 1000}
            value = {"verified": True, "capture_id": "wire", "frames": (("Request", 5), ("Accept", 6), ("PS_RDY", 7))}
        elif action == "cancel_spr":
            return
        elif action == "set_current":
            self.amps = params["amps"]
            value = {"amps": self.amps - 0.03 if self.wrong_current else self.amps}
            if self.defer_current:
                self.timeout_reply = (token, value)
                return
        elif action == "set_input":
            if not params["enabled"] and self.hold_off:
                return
            if self.enabled and not params["enabled"]:
                self.drpd_idle_after_ns = monotonic_ns() + self.drpd_idle_delay_ms * 1_000_000
            self.enabled = params["enabled"]
            if self.enabled:
                self.enabled_at_ns = monotonic_ns()
            self.capture.load.input_state_updated.emit(self.enabled)
            value = {"input_enabled": self.enabled}
        elif action == "renew_input_watchdog":
            if self.reject_watchdog_renewal:
                self.reply.emit(token, None, "负载看门狗未接受命令")
                return
            value = {}
        else:
            payload = ((100 << 10) | 300).to_bytes(4, "little")
            value = InquiryResult(InquiryRequest("GET_SOURCE_CAP"), status=InquiryStatus("RESPONSE", 7, "GET_SOURCE_CAP",
                                                                                        2, 1, len(payload)),
                                  payload=payload, capture_session="wire", started_us=90, received_us=110)
            frame = SimpleNamespace(record=object(), session_id="wire", session_index=4, message_name="Source_Capabilities",
                                    received_monotonic_ns=monotonic_ns(), timestamp_us=89 if self.stale_frame else 101,
                                    sender="Source", sop="SOP", crc="valid", inquiry=None, message=SimpleNamespace(body=payload))
            if self.late_frame:
                QTimer.singleShot(70, lambda: self.capture.drpd.batch_ready.emit([frame], 1))
            else:
                self.capture.drpd.batch_ready.emit([frame], 1)
        self.reply.emit(token, value, "")

    def sample(self):
        if self.invalid_telemetry:
            return
        self.sequence += 1
        current = self.amps if self.enabled else 0.
        voltage = self.loaded_voltage if self.enabled and self.loaded_voltage is not None else self.contract["voltage_v"]
        stamp = monotonic_ns()
        if self.enabled and stamp < self.enabled_at_ns + self.ramp_ms * 1_000_000:
            current *= 0.55
        self.capture.recorded_measurement.emit("electronic_load",
                                               SimpleNamespace(voltage_v=voltage, current_a=current, power_w=voltage * current),
                                               stamp, self.sequence)
        if stamp >= self.drpd_idle_after_ns:
            self.capture.recorded_measurement.emit("drpd", SimpleNamespace(voltage=voltage, current=current if self.simulated else 0.),
                                                   stamp, self.sequence)


class AutomationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.capture = SimulatedCapture(Path(self.temp.name) / "history.sqlite3")
        self.access = SimulatedAccess(self.capture)
        self.addCleanup(self.access.timer.stop)
        self.runner = AutomationRunner(self.capture, access=self.access)
        self.addCleanup(self._finish_active_run)
        self.plan = AutomationPlan.load(EXAMPLES / "fixed-5v-cc-simulation.json")

    def _finish_active_run(self):
        if self.runner.active:
            self.runner.cancel()
            self.wait(lambda: not self.runner.active, seconds=15)

    def wait(self, condition, seconds=8):
        end = monotonic() + seconds
        while not condition() and monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(condition(), self.runner.status)

    def finish(self, expected, *, seconds=8):
        self.wait(lambda: not self.runner.active, seconds=seconds)
        self.assertEqual(self.runner.outcome, expected, self.runner.reason)
        self.assertFalse(self.access.guarded)
        self.assertIsNotNone(self.runner.report_path, self.runner.report_error)
        return json.loads(self.runner.report_path.read_text(encoding="utf-8"))

    def test_simulated_current_enable_measure_and_close(self):
        self.access.late_frame = True
        self.assertTrue(self.runner.start(self.plan))
        self.assertFalse(self.runner.start(self.plan))
        report = self.finish("PASSED")
        self.assertTrue(report["run"]["metadata"]["simulated"])
        self.assertEqual(report["run"]["result"]["shutdown"], "已确认关闭")
        self.assertFalse(self.access.enabled)
        steps = [entry["payload"] for entry in report["events"]
                 if entry["kind"] == "step" and entry["payload"]["state"] == "PASSED"]
        self.assertEqual([step["id"] for step in steps], ["contract", "pd", "current", "on", "steady", "off"])
        self.assertEqual(steps[1]["evidence"]["frame"], 4)
        self.assertTrue(all(row["current_a"] == 0.1 for row in steps[4]["evidence"]["samples"]["electronic_load"]))

    def test_missing_cutoff_disallows_energizing(self):
        self.access.independent_cutoff_verified = False
        self.runner.start(self.plan)
        self.finish("FAILED")
        self.assertIn("独立失联关断", self.runner.reason)
        self.assertNotIn(("set_current", {"amps": .1}), self.access.actions)
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)

    def test_physical_load_requires_board_watchdog_readback(self):
        self.access.simulated = False
        self.runner.start(self.plan)
        report = self.finish("FAILED")
        checks = next(row["payload"] for row in report["events"] if row["kind"] == "preflight")
        self.assertFalse(checks["local_cutoff_available"])
        self.assertFalse(checks["temperature_valid"])
        self.assertIn("独立失联关断", self.runner.reason)
        self.assertNotIn(("set_current", {"amps": .1}), self.access.actions)
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)
        self.assertTrue(report["limitations"])

    def test_low_power_bench_uses_load_current_and_renews_watchdog(self):
        self.access.simulated = False
        self.access.watchdog_ms = 1500
        self.runner.start(AutomationPlan.load(EXAMPLES / "fixed-5v-cc-bench.json"))
        report = self.finish("PASSED")
        self.assertIn(("renew_input_watchdog", {}), self.access.actions)
        self.assertFalse(self.access.enabled)
        preflight = next(row["payload"] for row in report["events"] if row["kind"] == "preflight")
        self.assertTrue(preflight["local_cutoff_available"])
        self.assertFalse(preflight["temperature_valid"])

    def test_failed_watchdog_renewal_closes_input(self):
        self.access.simulated = False
        self.access.watchdog_ms = 1500
        self.access.reject_watchdog_renewal = True
        self.runner.start(self.plan)
        self.finish("FAILED")
        self.assertIn("看门狗", self.runner.reason)
        self.assertFalse(self.access.enabled)

    def test_spr_sweep_checks_fixed_and_three_pps_points_then_restores_fixed_5v(self):
        self.runner.start(AutomationPlan.load(EXAMPLES / "spr-no-load.json"))
        report = self.finish("PASSED")
        plan = next(row["payload"] for row in report["events"] if row["kind"] == "spr_plan")
        self.assertEqual([pdo["kind"] for pdo in plan["skipped"]], ["BATTERY", "UNKNOWN"])
        results = [row["payload"] for row in report["events"] if row["kind"] == "spr_point"]
        self.assertEqual([(row["contract"]["kind"], row["contract"]["voltage_v"]) for row in results],
                         [("FIXED", 5), ("SPR_PPS", 5), ("SPR_PPS", 12.5), ("SPR_PPS", 20), ("FIXED", 5)])
        self.assertTrue(results[-1]["restore"])
        self.assertTrue(all(sample["current_a"] == 0 for point in results
                            for sample in point["samples"]["electronic_load"]))
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)

    def test_spr_cc_runs_both_setpoints_at_5v_only_and_confirms_off_before_switching(self):
        self.access.drpd_idle_delay_ms = 300
        self.access.ramp_ms = 170
        self.runner.start(AutomationPlan.load(EXAMPLES / "spr-5v-cc.json"))
        self.wait(lambda: self.runner.state == "DISARMING" and self.runner.spr_load_amps == 0.05)
        QTest.qWait(100)
        self.assertEqual(self.runner.state, "DISARMING")
        self.assertNotIn(("set_current", {"amps": 0.1}), self.access.actions)
        report = self.finish("PASSED", seconds=15)
        rows = [row["payload"] for row in report["events"] if row["kind"] == "spr_load_point"]
        self.assertEqual([(row["request"]["pdo"]["position"], row["contract"]["voltage_v"], row["setpoint_a"]) for row in rows],
                         [(1, 5., 0.05), (1, 5., 0.1), (2, 5., 0.05), (2, 5., 0.1)])
        self.assertTrue(all(not row["shutdown"]["input_enabled"] and row["shutdown"]["measurement"]["current_a"] == 0
                            for row in rows))
        self.assertTrue(all(sample["current_a"] == row["setpoint_a"] for row in rows
                            for sample in row["samples"]["electronic_load"]))
        active = False
        for action, params in self.access.actions:
            if action == "set_input":
                active = params["enabled"]
            elif action in ("set_current", "request_spr_pdo"):
                self.assertFalse(active)
        self.assertFalse(active)
        self.assertEqual(self.access.amps, 0)
        assessment = _assessment(report["run"], report["events"], {"file": "archive.itest-session"})
        self.assertEqual(assessment["status"], "PASS")
        self.assertEqual(assessment["electrical_coverage"], {"status": "LIMITED", "completed_load_points": 4,
                                                           "planned_load_points": 4, "protocol_only_points": 2})
        first_load = next(event for event in report["events"] if event["kind"] == "spr_load_point")
        missing = [row for row in report["events"] if row is not first_load]
        self.assertEqual(_assessment(report["run"], missing, {"file": "archive.itest-session"})["status"], "INCOMPLETE")

    def test_spr_cc_stops_on_voltage_excursion_within_the_unloaded_spr_limit(self):
        self.access.loaded_voltage = 6.0
        self.runner.start(AutomationPlan.load(EXAMPLES / "spr-5v-cc.json"))
        report = self.finish("FAILED")
        self.assertIn("带载电压超出", self.runner.reason)
        self.assertEqual(self.runner.shutdown, "已确认关闭")
        self.assertFalse(self.access.enabled)
        self.assertFalse(any(row["kind"] == "spr_load_point" for row in report["events"]))
        self.assertEqual(sum(action == "request_spr_pdo" for action, _ in self.access.actions), 1)

    def test_spr_cc_rejects_setpoints_above_the_bench_limit(self):
        spec = json.loads(AutomationPlan.load(EXAMPLES / "spr-5v-cc.json").canonical)
        spec["steps"][-1]["parameters"]["load_points_a"] = [0.05, 0.105]
        with self.assertRaisesRegex(ValueError, "恒流点超出范围"):
            AutomationPlan.parse(spec)

    def test_physical_bench_rejects_limits_outside_low_power_range(self):
        self.access.simulated = False
        self.access.watchdog_ms = 1500
        spec = json.loads(self.plan.canonical)
        spec["limits"]["power_w"] = 1.2
        self.runner.start(AutomationPlan.parse(spec))
        self.finish("FAILED")
        self.assertIn("50–100 mA", self.runner.reason)
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)

    def test_setpoint_readback_mismatch_disallows_energizing(self):
        self.access.wrong_current = True
        self.runner.start(self.plan)
        self.finish("FAILED")
        self.assertIn("设流读回", self.runner.reason)
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)

    def test_prior_frame_does_not_satisfy_query(self):
        self.access.stale_frame = True
        self.runner.start(self.plan)
        self.finish("FAILED")
        self.assertIn("超时", self.runner.reason)
        self.assertNotIn(("set_current", {"amps": .1}), self.access.actions)

    def test_stale_measurements_cannot_confirm_shutdown(self):
        self.runner.start(self.plan)
        self.wait(lambda: self.access.enabled)
        self.access.invalid_telemetry = True
        report = self.finish("FAILED")
        self.assertFalse(self.access.enabled)
        self.assertEqual(self.runner.shutdown, "未确认")
        self.assertEqual(report["assessment"]["status"], "INCOMPLETE")
        self.assertEqual(report["assessment"]["execution_status"], "FAIL")

    def test_cancel_discards_late_command_reply(self):
        self.access.defer_current = True
        self.runner.start(self.plan)
        self.wait(lambda: self.access.timeout_reply is not None)
        self.runner.cancel()
        self.access.reply.emit(*self.access.timeout_reply, "")
        self.finish("CANCELLED")
        self.assertEqual(self.runner.shutdown, "已确认关闭")
        self.assertNotIn(("set_input", {"enabled": True}), self.access.actions)

    def test_loss_of_pd_attachment_during_load_stops_output(self):
        self.runner.start(self.plan)
        self.wait(lambda: self.access.enabled)
        self.capture.drpd_state = replace(self.capture.drpd_state, attach="DETACHED")
        self.finish("FAILED")
        self.assertIn("DRPD 合约", self.runner.reason)
        self.assertFalse(self.access.enabled)
        self.assertEqual(self.runner.shutdown, "已确认关闭")

    def test_journal_failure_during_load_stops_output(self):
        self.runner.start(self.plan)
        self.wait(lambda: self.access.enabled)
        self.runner.journal.stop("模拟记录写入失败")
        self.finish("FAILED")
        self.assertFalse(self.access.enabled)
        self.assertEqual(self.runner.shutdown, "已确认关闭")
        self.assertIn("模拟记录写入失败", self.runner.reason)

    def test_migrates_v1_records_and_marks_interrupted_run(self):
        with closing(sqlite3.connect(self.capture.store_path)) as connection, connection:
            connection.executescript(SCHEMA)
            connection.execute("INSERT INTO sessions(id,name,started_at,status,metadata) VALUES (?,?,?,'FINALIZED','{}')",
                               ("previous-session", "Earlier session", "2026-12-04T00:00:00Z"))
        with IntegratedTestStore(self.capture.store_path) as store:
            self.assertEqual(store.db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(store.session("previous-session")["name"], "Earlier session")
            with store.db:
                store.db.execute("INSERT INTO automation_runs(id,started_at,status,metadata) VALUES (?,?,'RUNNING','{}')",
                                 ("terminated-test", "2026-12-04T00:00:00Z"))
        row = recent_runs(self.capture.store_path)[0]
        self.assertEqual(row["status"], "INTERRUPTED")
        self.assertEqual(json.loads(row["result"])["shutdown"], "未确认")

    def test_plan_rejects_unbounded_current_and_control_in_no_load(self):
        spec = json.loads(self.plan.canonical)
        spec["steps"][2]["parameters"]["amps"] = 1
        with self.assertRaises(ValueError):
            AutomationPlan.parse(spec)
        spec["steps"][2]["parameters"]["amps"] = .1
        spec["mode"] = "no_load"
        with self.assertRaises(ValueError):
            AutomationPlan.parse(spec)

    def test_report_distinguishes_execution_from_evidence_completeness(self):
        run = {"status": "PASSED", "session_id": "test", "metadata": {"plan": {"steps": [{"id": "measure"}]}},
               "result": {"shutdown": "已确认关闭"}}
        events = [{"kind": "step", "payload": {"id": "measure", "state": "PASSED"}},
                  {"kind": "shutdown", "payload": {"input_enabled": False, "measurement": {"sequence": 11}}}]
        package = {"file": "test.itest-session"}
        self.assertEqual(_assessment(run, events, package)["status"], "PASS")
        self.assertEqual(_assessment(run, events, None)["status"], "INCOMPLETE")
        self.assertEqual(_assessment(run, events[:-1], package)["status"], "INCOMPLETE")
        for legacy, expected in (("FAILED", "FAIL"), ("CANCELLED", "ABORTED"), ("INTERRUPTED", "INTERRUPTED")):
            with self.subTest(outcome=legacy):
                result = _assessment({**run, "status": legacy}, events, package)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["execution_status"], expected)
