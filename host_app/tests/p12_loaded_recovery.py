"""Verify cancellation and independent CDC connection losses during real 5 V CC."""

import argparse
import json
from pathlib import Path
from time import monotonic_ns

from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

from automation_dual_hardware import checked_report, verify_watched_cutoff
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.integrated_test_store import utc_now
from integrated_dual_hardware import report, wait_for


class LoadedRecoveryBench:
    def __init__(self, window, args):
        self.window, self.args = window, args
        self.workspace = window.integrated_workspace
        self.runner, self.dialog = self.workspace.automation, self.workspace.automation_dialog
        self.load, self.drpd = window.device, window.pd_workspace.device
        self.input_state = None
        self.measurement = None
        self.load.input_state_updated.connect(self._input)
        self.load.measurements_updated.connect(self._measure)

    def _input(self, enabled):
        self.input_state = enabled

    def _measure(self, sample):
        self.measurement = sample

    def record(self, phase, **data):
        event = {"phase": phase, "time_utc": utc_now(), **data}
        with (self.args.output / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        report(event)

    def ready(self):
        wait_for(lambda: self.load.is_connected and self.input_state is False and self.measurement is not None
                 and abs(self.measurement.current_a) <= 0.05 and self.drpd.state.can_inquire_source
                 and self.drpd.state.sink_state == "PE_SNK_READY" and self.drpd.state.capture == "idle"
                 and self.drpd.state.device_capture is False and not self.drpd.state.capture_recovery_pending
                 and self.runner.can_start, "双机未恢复到可开始的空载状态", 25)

    def connect(self):
        self.load.connect_to(self.args.load_port)
        self.drpd.connect_port(self.args.drpd_port)
        self.ready()
        self.window.workspace_manager.select(2)
        self.workspace.automation_button.click()
        self.identity = (self.runner.capture.load_identity, self.drpd.state.identity)
        self.record("connected", load=self.identity[0], drpd=self.identity[1])

    def _start(self, *, load_enabled):
        if load_enabled:
            self.dialog.load_spr_cc_template()
        else:
            self.dialog.load_template()
        wait_for(self.dialog.start_button.isEnabled, "自动测试入口未就绪")
        self.dialog.start_button.click()
        if not self.runner.active:
            raise RuntimeError("自动测试未启动")

    def _loaded_sample(self):
        sample = self.runner.latest.get("electronic_load", {})
        if (self.runner.state == "RUNNING" and self.input_state is True and self.runner.input_expected
                and self.runner.spr_load_amps == 0.05 and 4.7 <= sample.get("voltage_v", 0) <= 5.3
                and 0.03 <= sample.get("current_a", 0) <= 0.15
                and monotonic_ns() - sample["received_ns"] < 500_000_000):
            return sample
        return None

    def exercise(self, case):
        self._start(load_enabled=True)
        wait_for(lambda: self._loaded_sample() is not None or not self.runner.active, "未进入实测 5 V 带载窗口", 20)
        sample = self._loaded_sample()
        if sample is None:
            raise RuntimeError(f"{case} 未进入实测带载窗口：{self.runner.reason}")
        run, capture = self.runner.run_id, self.runner.capture_id
        self.record("loaded", case=case, run_id=run, capture_id=capture, measurement=sample)
        trigger_ns = monotonic_ns()
        if case == "cancel":
            self.dialog.cancel_button.click()
        elif case == "drpd_cdc":
            # Close on the owning worker thread, without queuing a capture-stop command first.
            transport = self.drpd._worker._transport
            QTimer.singleShot(0, transport, transport.close)
        else:
            # Close the CDC transport directly. The application cannot send INP OFF afterward.
            self.load.transport.close()

        wait_for(lambda: not self.runner.active, f"{case} 后自动测试仍未收尾", 55)
        expected = "CANCELLED" if case == "cancel" else "FAILED"
        result = checked_report(self.window, self.args.output, expected)
        expected_shutdown = "未确认" if case == "load_cdc" else "已确认关闭"
        if result["shutdown"] != expected_shutdown or not result["session"] or not result["session"]["written"]:
            raise RuntimeError(f"{case} 的关断结论或保留证据与预期不符")
        if case != "cancel" and "设备连接中断" not in result["reason"]:
            raise RuntimeError(f"{case} 由其他错误先终止：{result['reason']}")
        data = json.loads(self.runner.report_path.read_text(encoding="utf-8"))
        confirmed = next((event["payload"]["measurement"] for event in data["events"]
                          if event["kind"] == "shutdown" and event["payload"].get("input_enabled") is False), None)
        if expected_shutdown == "已确认关闭" and (confirmed is None or confirmed["received_ns"] < trigger_ns):
            raise RuntimeError(f"{case} 缺少触发后的关断样本")
        self.record("interrupted", case=case, assessment=data["assessment"]["status"], **result)

        if case == "drpd_cdc":
            self.drpd.connect_port(self.args.drpd_port)
        elif case == "load_cdc":
            self.input_state, self.measurement = None, None
            self.load.connect_to(self.args.load_port)
        self.ready()
        if (self.runner.capture.load_identity, self.drpd.state.identity) != self.identity:
            raise RuntimeError("重连后的设备身份改变")
        recovered_capture = self.drpd.state.recovered_capture_session_id
        if case == "drpd_cdc" and recovered_capture != capture:
            raise RuntimeError("未在同一进程排空断开的 DRPD 捕获")
        recovered = {"current_a": self.measurement.current_a, "input_enabled": self.input_state,
                     "drpd_capture_recovered": recovered_capture}
        self.record("reconnected", case=case, **recovered)
        self._start(load_enabled=False)
        wait_for(lambda: not self.runner.active, "恢复后的空载自动测试未完成", 55)
        recovery_run = checked_report(self.window, self.args.output, "PASSED")
        if (self.runner.acceptance_status != "PASS" or recovery_run["shutdown"] != "已确认关闭"
                or self.runner.capture_id == capture or self.runner.run_id == run):
            raise RuntimeError("恢复测试未通过或沿用了旧会话标识")
        self.record("recovery_passed", case=case, **recovery_run)
        return {"case": case, "loaded_before": sample, "interrupted": result, "assessment": data["assessment"]["status"],
                "off_sample_ms": (confirmed["received_ns"] - trigger_ns) / 1e6 if confirmed else None,
                "recovered_readback": recovered, "recovery_run": recovery_run}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("load_port")
    parser.add_argument("drpd_port")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    if args.load_port.casefold() == args.drpd_port.casefold():
        parser.error("请提供两个独立串口")
    app = QApplication([])
    summary = {"watched_cutoff": verify_watched_cutoff(args), "cases": []}
    window = MainWindow(settings=QSettings(str(args.output / "gui.ini"), QSettings.Format.IniFormat))
    bench = LoadedRecoveryBench(window, args)
    try:
        bench.connect()
        for case in ("cancel", "drpd_cdc", "load_cdc"):
            summary["cases"].append(bench.exercise(case))
            (args.output / "acceptance.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
                                                         encoding="utf-8")
    finally:
        window.hide()
        window.close()
        wait_for(lambda: not window._workers_running(), "验收进程未释放双机", 60)
        app.processEvents()


if __name__ == "__main__":
    main()
