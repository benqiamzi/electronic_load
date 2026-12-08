"""Verify same-process DRPD and load USB reconnection on a fixed 5 V no-load bench."""

import argparse
from dataclasses import asdict
import json
from os import getpid
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QSettings
from PySide6.QtSerialPort import QSerialPortInfo
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from automation_dual_hardware import checked_report
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.automation_plan import AutomationPlan
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore, utc_now
from integrated_dual_hardware import report, wait_for


class UsbDevice:
    def __init__(self, port: str):
        info = next((item for item in QSerialPortInfo.availablePorts() if item.portName() == port), None)
        if info is None or not info.serialNumber():
            raise ValueError(f"{port} 缺少可用于重连的 USB 序列号")
        self.port = port
        self.serial = info.serialNumber()

    def current_port(self):
        return next((item.portName() for item in QSerialPortInfo.availablePorts() if item.serialNumber() == self.serial), "")

    def wait_for_presence(self, present, seconds):
        deadline = monotonic() + seconds
        while monotonic() < deadline:
            port = self.current_port()
            if bool(port) == present:
                return port
            QTest.qWait(600)
        raise RuntimeError(f"{self.port} 未{'重新枚举' if present else '从 USB 枚举中消失'}")


class RecoveryBench:
    def __init__(self, window, root):
        self.window, self.root = window, root
        self.workspace = window.integrated_workspace
        self.runner = self.workspace.automation
        self.dialog = self.workspace.automation_dialog
        self.load, self.drpd = window.device, window.pd_workspace.device
        self.input_states, self.load_errors, self.drpd_errors = [], [], []
        self.load.input_state_updated.connect(self.input_states.append)
        self.load.error_occurred.connect(self.load_errors.append)
        self.drpd.error.connect(self.drpd_errors.append)

    def record(self, phase, **data):
        event = {"phase": phase, "pid": getpid(), "time_utc": utc_now(), **data}
        with (self.root / "physical-events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        report(event)

    def connect(self, load_port, drpd_port):
        self.load.connect_to(load_port)
        self.drpd.connect_port(drpd_port)
        wait_for(lambda: self.load.is_connected and self.input_states and self.drpd.state.connection == "connected",
                 f"初次识别失败，负载 {load_port}，DRPD {drpd_port}", 20)
        self.sink_ready()
        self.window.workspace_manager.select(2)
        self.workspace.automation_button.click()
        self.window.show()
        self.dialog.load_template()
        self.identity = {"load": self.runner.capture.load_identity, "drpd": self.drpd.state.identity}
        self.record("connected", identity=self.identity, load=load_port, drpd=drpd_port)

    def sink_ready(self):
        if any(self.input_states):
            raise RuntimeError("空载验收发现电子负载输入已开启")
        wait_for(lambda: self.drpd.state.connection == "connected" and self.drpd.state.capture == "idle"
                 and not self.drpd.state.capture_recovery_pending and self.drpd.state.device_capture is False
                 and self.drpd.state.role, "DRPD 候选连接尚未完成捕获恢复", 40)
        if self.drpd.state.role != "SINK":
            self.drpd.set_bus_role.emit("SINK")
        wait_for(lambda: self.drpd.state.can_inquire_source and self.drpd.state.sink_state == "PE_SNK_READY",
                 "DRPD 未恢复 SINK 固定合约", 25)

    def start(self, *, for_unplug=False):
        self.dialog.load_template()
        if for_unplug:
            spec = json.loads(self.dialog.plan.canonical)
            spec["name"] = "P8 空载实物断开验证"
            spec["limits"]["max_age_s"] = 10
            spec["steps"][-1]["parameters"]["window_s"] = 111
            spec["steps"][-1]["timeout_s"] = 118
            self.dialog.set_plan(AutomationPlan.parse(spec))
        wait_for(self.dialog.start_button.isEnabled, "自动测试无法启动")
        self.dialog.start_button.click()
        if for_unplug:
            wait_for(lambda: self.runner.state == "RUNNING" and self.runner.step_index == 2, "未进入空载测量窗口", 18)

    def reopen(self, instrument, port):
        if instrument == "load":
            self.input_states.clear()
            self.load.connect_to(port)
            wait_for(lambda: self.load.is_connected and self.input_states, "电子负载未完成身份与输入读回", 5)
            if self.runner.capture.load_identity != self.identity["load"] or self.input_states[-1]:
                raise RuntimeError("重连的电子负载身份或输入状态与预期不符")
        else:
            self.drpd.connect_port(port)
            wait_for(lambda: self.drpd.state.connection == "connected", "DRPD 未完成身份读回", 10)
            if self.drpd.state.identity != self.identity["drpd"]:
                raise RuntimeError("重连的 DRPD 身份与预期不符")

    def reopen_device(self, instrument, device):
        port = device.wait_for_presence(True, 95)
        for attempt in range(1, 4):
            QTest.qWait(900)
            try:
                self.reopen(instrument, port)
            except RuntimeError as exc:
                self.record("reopen_retry", instrument=instrument, attempt=attempt, message=str(exc))
                if attempt == 3:
                    raise
            else:
                return port

    def physical_recovery(self, instrument, devices):
        device = devices[instrument]
        self.start(for_unplug=True)
        old_run, old_session, old_capture = self.runner.run_id, self.runner.session_id, self.runner.capture_id
        before = self.runner.capture.progress.written
        self.record("unplug_ready", instrument=instrument, port=device.port, usb_serial=device.serial,
                    run_id=old_run, session_id=old_session, capture_id=old_capture, committed_before=before,
                    drpd=asdict(self.drpd.state), output=str(self.root))
        device.wait_for_presence(False, 100)
        self.record("usb_removed", instrument=instrument)
        wait_for(lambda: not self.runner.active, "断开后旧测试未结束", 60)
        failure = checked_report(self.window, self.root, "FAILED")
        if failure["session"]["status"] != "FAILED" or self.runner.session_id != old_session:
            raise RuntimeError("断开测试未保留原失败会话")
        failure_data = json.loads(self.runner.report_path.read_text(encoding="utf-8"))
        self.record("interrupted_run", instrument=instrument, drpd=asdict(self.drpd.state), **failure)
        expected_status = "INCOMPLETE" if failure["shutdown"] == "未确认" or not failure["evidence"] else "FAIL"
        if failure_data["assessment"]["status"] != expected_status:
            raise RuntimeError("实物断开报告状态与证据不符")
        if not any(fragment in failure["reason"] for fragment in ("设备连接中断", "电子负载已断开", "DRPD 已断开")):
            raise RuntimeError(f"旧测试先因其他原因终止，{failure['reason']}")

        reopened_port = self.reopen_device(instrument, device)
        if self.drpd.state.connection != "connected":
            port = self.reopen_device("drpd", devices["drpd"])
            self.record("peer_reopened", instrument="drpd", port=port)
        self.sink_ready()
        if not self.load.is_connected:
            port = self.reopen_device("load", devices["load"])
            self.record("peer_reopened", instrument="load", port=port)
        wait_for(lambda: self.runner.can_start, "两台仪表尚未同时就绪", 20)
        recovered_state = asdict(self.drpd.state)
        self.record("reopen_ready", instrument=instrument, port=reopened_port, drpd=recovered_state)
        self.start()
        wait_for(lambda: not self.runner.active, "重连后的新自动测试未完成", 60)
        success = checked_report(self.window, self.root, "PASSED")
        if self.runner.acceptance_status != "PASS" or self.runner.session_id == old_session or self.runner.capture_id == old_capture:
            raise RuntimeError("新会话缺少通过证据或沿用旧会话标识")
        with IntegratedTestStore(self.runner.capture.store_path) as store:
            frames = [json.loads(row["payload"]) for row in store.events(self.runner.session_id, "protocol_event")]
        if not frames or {row["drpd_session_id"] for row in frames} != {self.runner.capture_id}:
            raise RuntimeError("新会话的报文引用混入旧子会话")
        result = {"instrument": instrument, "old": failure, "new": success, "new_frames": len(frames),
                  "before_removal_capture_id": old_capture, "after_reopen_drpd": recovered_state,
                  "new_capture_id": self.runner.capture_id, "port": reopened_port, "pid": getpid()}
        self.record("physical_recovery_passed", **result)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("load_port")
    parser.add_argument("drpd_port")
    parser.add_argument("output", type=Path)
    parser.add_argument("--instrument", choices=("both", "drpd", "load"), default="both")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir(parents=True)
    devices = {"drpd": UsbDevice(args.drpd_port), "load": UsbDevice(args.load_port)}
    app = QApplication([])
    window = MainWindow(settings=QSettings(str(root / "ui.ini"), QSettings.Format.IniFormat))
    bench = RecoveryBench(window, root)
    results = []
    try:
        bench.connect(args.load_port, args.drpd_port)
        for instrument in devices if args.instrument == "both" else (args.instrument,):
            results.append(bench.physical_recovery(instrument, devices))
            (root / "acceptance.json").write_text(
                json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except (OSError, RuntimeError, ValueError) as exc:
        bench.record("error", message=str(exc), load_errors=bench.load_errors[-5:], drpd_errors=bench.drpd_errors[-5:])
        raise
    finally:
        window.hide()
        window.close()
        wait_for(lambda: not window._workers_running(), "实物恢复验收进程未结束", 60)
        app.processEvents()


if __name__ == "__main__":
    main()
