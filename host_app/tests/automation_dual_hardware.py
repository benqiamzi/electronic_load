"""Run fixed 5 V empty-load or low-power CC acceptance with real instruments."""

import argparse
from contextlib import closing
import json
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QIODevice, QSettings
from PySide6.QtSerialPort import QSerialPort, QSerialPortInfo
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.automation_journal import export_report
from electronic_load_gui.services.automation_plan import AutomationPlan
from electronic_load_gui.services.integrated_session_package import IntegratedSessionPackage
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore
from integrated_dual_hardware import report, wait_for


def checked_report(window, target, expected):
    runner = window.integrated_workspace.automation
    if runner.outcome != expected or runner.report_path is None:
        raise RuntimeError(f"{expected}: {runner.outcome}, {runner.reason}, {runner.report_error}")
    data = json.loads(runner.report_path.read_text(encoding="utf-8"))
    if data["run"]["status"] != expected:
        raise RuntimeError("运行报告状态不一致")
    session = data["session"]
    with IntegratedTestStore(runner.capture.store_path) as store:
        regenerated = json.loads(export_report(store, runner.run_id, target / "regenerated").read_text(encoding="utf-8"))
        if data["run"] != regenerated["run"] or data["events"] != regenerated["events"]:
            raise RuntimeError("历史报告的判定与证据不同")
        if data["session_package"]:
            archive = runner.report_path.parent / data["session_package"]["file"]
            with IntegratedTestStore(target / "roundtrip.sqlite3") as restored:
                session_id, imported = IntegratedSessionPackage().restore(restored, archive)
                if session_id != session["id"] or not imported:
                    raise RuntimeError("会话包未成功导入")
                rows = list(restored.events(session_id))
                if [tuple(row) for row in rows] != [tuple(row) for row in store.events(session_id)]:
                    raise RuntimeError("导入的证据与原始采集记录不同")
            by_sequence = {row["sequence"]: row for row in rows}
            protocol = [json.loads(row["payload"]) for row in rows if row["event_type"] == "protocol_event"]
            for event in data["events"]:
                payload = event["payload"]
                evidence = payload.get("evidence", {})
                if event["kind"] in ("spr_point", "spr_load_point"):
                    evidence = payload
                    proof = payload["protocol"]
                    for name, frame in proof["frames"]:
                        if not any((item["drpd_session_id"], item["drpd_frame"], item["message_name"]) ==
                                   (proof["capture_id"], frame, name) for item in protocol):
                            raise RuntimeError("SPR 协商引用的报文未出现在会话包")
                if "frame" in evidence:
                    if not any((item["drpd_session_id"], item["drpd_frame"], item["message_name"]) ==
                               (evidence["drpd_session_id"], evidence["frame"], evidence["message"]) for item in protocol):
                        raise RuntimeError("报告的 PD 帧引用未出现在会话包")
                samples = [row for group in evidence.get("samples", {}).values() for row in group]
                if payload.get("measurement"):
                    samples.append(payload["measurement"])
                if event["kind"] == "spr_load_point":
                    samples.append(payload["shutdown"]["measurement"])
                for sample in samples:
                    row = by_sequence[sample["sequence"]]
                    raw = json.loads(row["payload"])
                    if ((raw.get("voltage_v", raw.get("voltage")), raw.get("current_a", raw.get("current"))) !=
                            (sample["voltage_v"], sample["current_a"])):
                        raise RuntimeError("报告的采样引用与会话包数据不同")
    return {"id": runner.run_id, "outcome": expected, "reason": runner.reason, "shutdown": runner.shutdown,
            "report": str(runner.report_path), "session": session, "evidence": data["session_package"]}


def open_bench_port(name):
    port = QSerialPort(name)
    port.setBaudRate(115200)
    if not port.open(QIODevice.OpenModeFlag.ReadWrite):
        raise RuntimeError(f"{name} 无法打开，{port.errorString()}")
    if not port.setDataTerminalReady(True):
        port.close()
        raise RuntimeError(f"{name} 无法设置 DTR")
    QTest.qWait(120)
    port.clear()
    return port


def bench_query(port, command, *, response=True):
    wire = (command + "\n").encode("ascii")
    if port.write(wire) != len(wire) or (port.bytesToWrite() and not port.waitForBytesWritten(450)):
        raise RuntimeError(f"{port.portName()} 无法发送 {command}")
    if not response:
        return None
    deadline = monotonic() + 0.5
    while not port.canReadLine() and monotonic() < deadline:
        port.waitForReadyRead(50)
    if not port.canReadLine():
        raise RuntimeError(f"{port.portName()} 等待 {command} 超时")
    return bytes(port.readLine()).decode("ascii").strip()


def verify_watched_cutoff(args):
    """Prove watchdog expiry with USB open, then exercise DTR shutdown under load."""
    with closing(open_bench_port(args.drpd_port)) as drpd, closing(open_bench_port(args.load_port)) as load:
        load_identity = bench_query(load, "*IDN?")
        if (not load_identity.startswith("ElectronicLoad,EL-F411,") or bench_query(load, "INP?") != "0"
                or not bench_query(load, "STAT?").startswith("DISABLED,NONE,")
                or not bench_query(load, "DIAG:MEAS?").startswith("1,1,")
                or bench_query(drpd, "SINK:STATUS?") != "PE_SNK_READY"
                or not bench_query(drpd, "SINK:STATUS:PDO?").startswith("FIXED,")
                or float(bench_query(drpd, "SINK:STATUS:VOLTAGE?")) != 5000):
            raise RuntimeError("台架须为无故障、输入关闭的 EL-F411，DRPD 须保持固定 5 V 合约")
        if tuple(map(int, load_identity.split(",")[-1].split("."))) < (0, 3, 10):
            raise RuntimeError("低功率台架测试要求电子负载固件 0.3.10 或更高版本")
        timeout, initial_trips = map(int, bench_query(load, "SYST:WDOG?").split(","))
        if not 1000 <= timeout <= 1500:
            raise RuntimeError("本地看门狗超时读回不在允许范围内")
        previous_setpoint = float(bench_query(load, "SOUR:CURR?"))

        def measurement():
            voltage, current, power, *_ = map(float, bench_query(load, "MEAS:ALL?").split(","))
            if not (4.7 <= voltage <= 5.5 and abs(current) <= 0.2 and abs(power) <= 1):
                raise RuntimeError(f"带载读数超出低功率范围，{voltage:g} V / {current:g} A / {power:g} W")
            return {"voltage_v": voltage, "current_a": current, "power_w": power}

        def start_watched():
            if bench_query(load, "INP:WDOG ON") != "1" or bench_query(load, "INP?") != "1":
                raise RuntimeError("无法确认受看门狗保护的输入已开启")
            deadline = monotonic() + 0.85
            while monotonic() < deadline:
                sample = measurement()
                if 0.06 <= sample["current_a"] <= 0.14:
                    return sample
                QTest.qWait(25)
            raise RuntimeError("未测到固定 5 V / 100 mA 的带载电流")

        try:
            bench_query(load, "SOUR:CURR 0.1", response=False)
            if not bench_query(load, "SYST:ERR?").startswith("0,") or float(bench_query(load, "SOUR:CURR?")) != 0.1:
                raise RuntimeError("100 mA 设流读回失败")
            under_load = start_watched()
            if bench_query(load, "INP:WDOG:KEEP") != "1":
                raise RuntimeError("看门狗首次续约失败")
            last_keep = monotonic()
            last_on_ms = None
            first_off_ms = None
            while monotonic() - last_keep < 2.5:
                enabled = bench_query(load, "INP?")
                elapsed_ms = (monotonic() - last_keep) * 1000
                if enabled == "1":
                    last_on_ms = elapsed_ms
                elif enabled == "0":
                    first_off_ms = elapsed_ms
                    break
                else:
                    raise RuntimeError(f"无效的输入状态读回 {enabled}")
                QTest.qWait(35)
            timeout_trips = int(bench_query(load, "SYST:WDOG?").split(",")[1])
            late_renewal = bench_query(load, "INP:WDOG:KEEP")
            QTest.qWait(150)
            after_timeout = measurement()
            if (last_on_ms is None or first_off_ms is None or not timeout - 100 <= first_off_ms <= timeout + 250
                    or timeout_trips != initial_trips + 1 or late_renewal != "0" or abs(after_timeout["current_a"]) > 0.05):
                raise RuntimeError(f"保持 USB 打开时的关断校验失败，{first_off_ms} ms，计数 {timeout_trips}")

            before_dtr = start_watched()
            dropped_at = monotonic()
            if not load.setDataTerminalReady(False):
                raise RuntimeError("无法撤销 DTR")
            QTest.qWait(150)
            if not load.setDataTerminalReady(True) or bench_query(load, "INP?") != "0":
                raise RuntimeError("DTR 恢复后未读到输入关闭")
            dtr_readback_ms = (monotonic() - dropped_at) * 1000
            after_dtr = measurement()
            if (abs(after_dtr["current_a"]) > 0.05
                    or int(bench_query(load, "SYST:WDOG?").split(",")[1]) != timeout_trips):
                raise RuntimeError("未证实 DTR 在看门狗到期前独立关断")

            result = {"identity": load_identity, "timeout_ms": timeout, "last_on_ms": last_on_ms,
                      "first_off_ms": first_off_ms, "before_timeout": under_load, "after_timeout": after_timeout,
                      "trips_before": initial_trips, "trips_after_timeout": timeout_trips, "late_renewal": late_renewal,
                      "before_dtr": before_dtr, "after_dtr": after_dtr, "dtr_off_readback_ms": dtr_readback_ms}
        finally:
            load.setDataTerminalReady(True)
            bench_query(load, "INP OFF", response=False)
            if bench_query(load, "INP?") != "0":
                raise RuntimeError("看门狗测试后无法确认输入关闭")
            bench_query(load, f"SOUR:CURR {previous_setpoint:.4f}", response=False)
        (args.output / "watched-cutoff.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        report({"phase": "watched_cutoff", **result})
        return result


def run(window, args):
    workspace = window.integrated_workspace
    load, drpd = window.device, window.pd_workspace.device
    runner, dialog = workspace.automation, workspace.automation_dialog
    states = []
    errors = []
    load.input_state_updated.connect(states.append)
    load.error_occurred.connect(errors.append)
    drpd.error.connect(errors.append)
    load.connect_to(args.load_port)
    drpd.connect_port(args.drpd_port)
    wait_for(lambda: states and drpd.state.can_inquire_source and drpd.state.sink_state == "PE_SNK_READY"
             and runner.can_start, "台架未进入 SINK/READY", 20)
    if states[-1]:
        raise RuntimeError("台架输入已开启")
    window.workspace_manager.select(2)
    workspace.automation_button.click()
    dialog.load_template()
    report({"phase": "connected", "load": args.load_port, "drpd": args.drpd_port})
    results = []
    if args.spr or args.spr_cc:
        if args.spr_cc:
            dialog.load_spr_cc_template()
        else:
            dialog.load_spr_template()
        wait_for(dialog.start_button.isEnabled, "SPR 自动测试按钮不可用")
        dialog.start_button.click()
        wait_for(lambda: not runner.active, "SPR 自动测试未完成", 150)
        result = checked_report(window, args.output, "PASSED")
        if runner.shutdown != "已确认关闭" or states[-1] or any(states) != args.spr_cc:
            raise RuntimeError("SPR 输入启停或最终关断读回与方案不符")
        data = json.loads(runner.report_path.read_text(encoding="utf-8"))
        points = [event["payload"] for event in data["events"] if event["kind"] == "spr_point"]
        result["spr_points"] = [{"position": point["request"]["pdo"]["position"],
                                 "kind": point["request"]["pdo"]["kind"],
                                 "voltage_v": point["contract"]["voltage_v"],
                                 "restore": point["restore"], "frames": point["protocol"]["frames"]}
                                for point in points]
        if args.spr_cc:
            coverage = data["assessment"]["electrical_coverage"]
            load_points = [event["payload"] for event in data["events"] if event["kind"] == "spr_load_point"]
            if (data["assessment"]["status"] != "PASS" or coverage["status"] != "LIMITED" or not load_points
                    or any(point["contract"]["voltage_v"] != 5 or point["shutdown"]["input_enabled"] is not False
                           for point in load_points)):
                raise RuntimeError("5 V 恒流点缺少有效的测量或关断证据")
            result["electrical_coverage"] = coverage
            result["load_points"] = [{"pdo": point["request"]["pdo"]["position"], "setpoint_a": point["setpoint_a"],
                                      "current_a": [min(e["current_a"] for e in point["samples"]["electronic_load"]),
                                                    max(e["current_a"] for e in point["samples"]["electronic_load"])],
                                      "off_current_a": point["shutdown"]["measurement"]["current_a"]}
                                     for point in load_points]
        report({"phase": "spr", **result})
        return [result]
    if args.fixed_5v_cc:
        dialog.load_low_power_template()
        for round_number in range(1, 4):
            first_state = len(states)
            wait_for(dialog.start_button.isEnabled, "恒流测试按钮不可用")
            dialog.start_button.click()
            wait_for(lambda: not runner.active, "恒流测试未完成", 60)
            result = checked_report(window, args.output, "PASSED")
            if runner.shutdown != "已确认关闭" or not any(states[first_state:]) or states[-1]:
                raise RuntimeError("未取得完整的带载和输入关闭读回")
            results.append(result)
            report({"phase": "fixed_5v_cc", "round": round_number, **result})
        return results

    for expected in ("PASSED", "FAILED", "CANCELLED"):
        dialog.load_template()
        if expected == "FAILED":
            plan = json.loads(dialog.plan.canonical)
            # Force a measurement verdict while keeping the real fixed 5 V contract and input OFF.
            plan["steps"][2]["parameters"]["voltage_tolerance_v"] = 0.001
            plan["steps"][2]["timeout_s"] = 3
            dialog.set_plan(AutomationPlan.parse(plan))
        wait_for(dialog.start_button.isEnabled, "综合自动测试按钮不可用")
        dialog.start_button.click()
        if expected == "CANCELLED":
            wait_for(lambda: runner.state == "RUNNING", "未进入运行态")
            dialog.cancel_button.click()
        wait_for(lambda: not runner.active, "自动测试未完成", 60)
        result = checked_report(window, args.output, expected)
        if runner.shutdown != "已确认关闭" or any(states):
            raise RuntimeError("自动测试未保持输入关闭")
        results.append(result)
        report({"phase": "result", **result})
    if args.physical_unplug or args.serial_reopen:
        serial = next(port.serialNumber() for port in QSerialPortInfo.availablePorts() if port.portName() == args.load_port)

        def find_load():
            return next((port.portName() for port in QSerialPortInfo.availablePorts() if port.serialNumber() == serial), "")

        plan = json.loads(dialog.plan.canonical)
        plan["limits"]["max_age_s"] = 10
        plan["steps"][2]["parameters"]["window_s"] = 90
        plan["steps"][2]["timeout_s"] = 115
        dialog.set_plan(AutomationPlan.parse(plan))
        dialog.start_button.click()
        wait_for(lambda: runner.state == "RUNNING" and runner.step_index == 2, "未进入空载测量窗口")
        if args.physical_unplug:
            report({"phase": "unplug_ready", "load": args.load_port, "run_id": runner.run_id})
            wait_for(lambda: not find_load(), "未观察到电子负载实物脱离", 100)
        else:
            load.disconnect_device()
        wait_for(lambda: not runner.active, "断线后自动测试未完成", 45)
        result = checked_report(window, args.output, "FAILED")
        if result["shutdown"] != "未确认":
            raise RuntimeError("断线后的输入状态不应记为已确认")
        report({"phase": "unplugged" if args.physical_unplug else "serial_closed", **result})
        results.append(result)
        wait_for(find_load, "未观察到电子负载重新枚举", 90)
        for attempt in range(3):
            if load.is_connected:
                break
            QTest.qWait(800)
            if port := find_load():
                load.connect_to(port)
                try:
                    wait_for(lambda: load.is_connected, "负载未完成识别", 3)
                except RuntimeError:
                    report({"phase": "reconnect_retry", "attempt": attempt + 1, "port": port, "errors": errors[-4:]})
        wait_for(lambda: drpd.state.capture_drained, f"DRPD 未确认排空，{drpd.state}", 25)
        dialog.load_template()
        report({"phase": "reconnect_ready", "load_connected": load.is_connected, "device_capture": drpd.state.device_capture,
                "drpd_capture": drpd.state.capture, "run_can_start": runner.can_start, "errors": errors[-4:]})
        wait_for(dialog.start_button.isEnabled, "重新连接后无法开始自动测试", 25)
        dialog.start_button.click()
        wait_for(lambda: not runner.active, "恢复测试未完成", 60)
        restored = checked_report(window, args.output, "PASSED")
        report({"phase": "reconnected", **restored})
        results.append(restored)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("load_port")
    parser.add_argument("drpd_port")
    parser.add_argument("output", type=Path)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--physical-unplug", action="store_true")
    modes.add_argument("--serial-reopen", action="store_true")
    modes.add_argument("--fixed-5v-cc", action="store_true", help="先验证本地关断，再运行三轮固定 5 V / 100 mA 实机测试")
    modes.add_argument("--spr", action="store_true", help="保持输入关闭，逐档核对 SPR 协商报文和 VBUS")
    modes.add_argument("--spr-cc", action="store_true", help="逐档核对 SPR，在 5 V 点执行分级恒流并确认每点关断")
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)
    if args.load_port.casefold() == args.drpd_port.casefold():
        parser.error("请提供两个独立的串口")
    app = QApplication([])
    cutoff = verify_watched_cutoff(args) if args.fixed_5v_cc else None
    window = MainWindow(settings=QSettings(str(args.output / "gui.ini"), QSettings.Format.IniFormat))
    began = monotonic()
    try:
        results = run(window, args)
    finally:
        window.hide()
        window.close()
        wait_for(lambda: not window._workers_running(), "双设备未安全释放", 60)
        app.processEvents()
    (args.output / "acceptance.json").write_text(
        json.dumps({"elapsed_s": monotonic() - began, "watched_cutoff": cutoff, "results": results},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    report({"phase": "completed", "output": str(args.output)})


if __name__ == "__main__":
    main()
