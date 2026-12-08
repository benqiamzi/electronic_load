"""Validate the formal integrated workspace with two real USB CDC instruments."""

import argparse
from collections import Counter
from dataclasses import asdict
from datetime import datetime
import json
from os import getpid
from pathlib import Path
from time import monotonic, monotonic_ns, process_time

from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtSerialPort import QSerialPortInfo
from PySide6.QtWidgets import QApplication

from drpd_long_capture import peak_working_set, process_memory
from electronic_load_gui.devices.drpd.__main__ import _delay
from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.capture_file import CaptureReader
from electronic_load_gui.services.integrated_session_package import IntegratedSessionPackage
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore


def wait_for(condition, message, seconds=15):
    deadline = monotonic() + seconds
    while not condition():
        if monotonic() >= deadline:
            raise RuntimeError(message)
        _delay(25)


def report(result):
    print(json.dumps(result, default=str, ensure_ascii=False), flush=True)


def statistics(rows, field):
    times = [row["offset_ns"] for row in rows]
    values = [json.loads(row["payload"])[field] for row in rows]
    return {"count": len(rows), "voltage_range_v": [min(values), max(values)],
            "max_gap_ms": max((b - a for a, b in zip(times, times[1:])), default=0) / 1e6,
            "span_seconds": (times[-1] - times[0]) / 1e9}


def physical_disconnect(window, args):
    """Wait for the operator to remove and reconnect the load's PC-side USB cable."""
    controller, workspace = window.integrated_controller, window.integrated_workspace
    load, drpd = window.device, window.pd_workspace.device
    serial = next((port.serialNumber() for port in QSerialPortInfo.availablePorts()
                   if port.portName() == args.load_port), "")

    def load_port():
        return next((port.portName() for port in QSerialPortInfo.availablePorts()
                     if (serial and port.serialNumber() == serial) or (not serial and port.portName() == args.load_port)), None)

    workspace.session_name.setText("USB CDC 实物拔插验收")
    workspace.start_button.click()
    wait_for(lambda: controller.state == "RECORDING" and controller.progress.written >= 5, "拔插验收会话未进入记录状态")
    report({"phase": "unplug_ready", "port": args.load_port, "session_id": controller.session_id})
    wait_for(lambda: not load_port() and controller.state == "FAILED", "未观察到 USB CDC 实物断开", 90)
    wait_for(lambda: drpd.state.capture_drained, "物理断线后 DRPD 未确认排空")
    with IntegratedTestStore(controller.store_path) as store:
        failure = store.session(controller.session_id)
        if not failure or failure["status"] != "FAILED" or not failure["written"]:
            raise RuntimeError("物理断线后未保留失败会话")
    report({"phase": "usb_removed", "failed_session": failure["id"], "retained_records": failure["written"]})
    wait_for(load_port, "未观察到 USB CDC 重新枚举", 90)
    samples = []
    load.measurements_updated.connect(samples.append)
    reopened = load_port()
    load.connect_to(reopened)
    wait_for(lambda: load.is_connected and samples, "重新枚举后未恢复测量")
    return {"physical_disconnect": True, "initial_port": args.load_port, "reconnected_port": reopened,
            "measurement_after_reconnect": asdict(samples[-1]), "failure_session": failure,
            "drpd_drained": drpd.state.capture_drained}


def baseline(window, root, args):
    pd = window.pd_workspace
    drpd = pd.device
    load = window.device
    controller, workspace = window.integrated_controller, window.integrated_workspace
    errors, load_samples, drpd_samples, input_states = [], [], [], []
    load.error_occurred.connect(errors.append)
    drpd.error.connect(errors.append)
    load.measurements_updated.connect(load_samples.append)
    load.input_state_updated.connect(input_states.append)
    drpd.telemetry_sampled.connect(drpd_samples.append)
    load.connect_to(args.load_port)
    drpd.connect_port(args.drpd_port)
    wait_for(lambda: errors or (load_samples and drpd_samples and input_states and drpd.state.role), "双设备回读超时")
    report({"phase": "preflight", "ports": [args.load_port, args.drpd_port], "load_identity": controller.load_identity,
            "load": asdict(load_samples[-1]) if load_samples else None, "drpd": asdict(drpd_samples[-1]) if drpd_samples else None,
            "drpd_state": asdict(drpd.state), "errors": errors})
    if errors:
        raise RuntimeError(errors[-1])
    if input_states[-1]:
        raise RuntimeError("电子负载输入已开启，本轮空载验收未启动")
    if not drpd.state.can_inquire_source or drpd.state.sink_state != "PE_SNK_READY":
        drpd.refresh_status.emit()
        wait_for(lambda: drpd.state.can_inquire_source and drpd.state.sink_state == "PE_SNK_READY", "DRPD SINK 未就绪")
    window.workspace_manager.select(2)
    window.show()
    wait_for(workspace.start_button.isEnabled, "正式综合页无法启动记录")
    if args.physical_unplug:
        return physical_disconnect(window, args)
    contract = None
    if args.long_acceptance:
        replies = {}
        drpd.automation_reply.connect(lambda token, values, error: replies.update({token: (values, error)}))
        drpd.automation_guard.emit(True)
        try:
            drpd.automation_query.emit("p8-long-contract", "read_contract")
            wait_for(lambda: "p8-long-contract" in replies, "长采固定 5 V 合约读回超时")
            contract, error = replies["p8-long-contract"]
            if error or contract["kind"] != "FIXED" or contract["voltage_v"] != 5:
                raise RuntimeError(f"长采要求固定 5 V 空载，{error or contract}")
            report({"phase": "fixed_contract", **contract})
        finally:
            drpd.automation_guard.emit(False)
    workspace.session_name.setText(f"第四阶段 {args.seconds / 60:g} 分钟空载长采" if args.long_acceptance else "第二阶段双机验收")
    workspace.start_button.click()
    wait_for(lambda: controller.state in ("RECORDING", "FAILED"), "正式会话捕获启动超时")
    if controller.state != "RECORDING":
        raise RuntimeError(controller.progress.reason)
    started = last_tick = monotonic()
    peak_gap = 0

    def heartbeat():
        nonlocal last_tick, peak_gap
        now = monotonic()
        peak_gap = max(peak_gap, now - last_tick)
        last_tick = now

    timer = QTimer(interval=20)
    timer.timeout.connect(heartbeat)
    timer.start()
    inquiries = []
    next_inquiry, next_report = 4, 60
    inspection = []
    cpu_at_start = process_time()

    def checkpoint(elapsed):
        row = {"seconds": round(elapsed, 3), "records": controller.progress.written,
               "pending": controller.progress.pending, "pd_pending": drpd.state.metrics.pending,
               "pd_frames": drpd.state.count, "pd_device_queue": drpd.state.queue, "cpu_s": process_time() - cpu_at_start,
               "monotonic_ns": monotonic_ns(), "peak_commit_latency_ms": controller.peak_commit_latency_ns / 1e6,
               "ui_20ms_max_gap_ms": peak_gap * 1000, **(process_memory() or {})}
        inspection.append(row)
        with (root / "progress.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    report({"phase": "started", "session_id": controller.session_id, "capture_id": drpd.state.capture_session_id,
            "pid": getpid(), "output": str(root)})
    if args.long_acceptance:
        checkpoint(0)
    try:
        while (elapsed := monotonic() - started) < args.seconds:
            if controller.state != "RECORDING" or input_states[-1]:
                raise RuntimeError(f"空载记录条件变化，{controller.progress.reason or controller.state}")
            if elapsed >= next_inquiry and not drpd.state.inquiry_busy:
                drpd.query_source.emit()
                inquiries.append(elapsed)
                next_inquiry += 58
            if elapsed >= next_report:
                for page in (0, 1, 2):
                    window.workspace_manager.select(page)
                if args.long_acceptance:
                    report({"phase": "recording", **checkpoint(elapsed)})
                else:
                    report({"phase": "recording", "seconds": round(elapsed, 2), "records": controller.progress.written,
                            "pending": controller.progress.pending, "pd_frames": drpd.state.count})
                next_report += 60
            _delay(50)
    finally:
        timer.stop()
    if args.long_acceptance:
        checkpoint(elapsed)
    workspace.finish_button.click()
    wait_for(lambda: not controller.active, "正式会话停止及归档超时", 60)
    if controller.state != "FINALIZED":
        raise RuntimeError(controller.progress.reason)
    state = drpd.state
    queue_peak = controller.progress.peak_pending
    identifier = controller.session_id
    capture_id = state.capture_session_id
    archive = root / "capture.drpd"
    pd.export_capture("live", "raw", archive)
    wait_for(lambda: archive.is_file() and not pd._exporting, "独立 USB PD 原始捕获导出超时")
    target = root / "dual-hardware.itest-session"
    with IntegratedTestStore(controller.store_path) as store:
        package = IntegratedSessionPackage()
        manifest = package.export(store, identifier, target)
        existing = [tuple(row) for row in store.events(identifier)]
        electrical = statistics(list(store.events(identifier, "measurement")), "voltage_v")
        bus = statistics(list(store.events(identifier, "analog_sample")), "voltage")
        protocol = [json.loads(row["payload"]) for row in store.events(identifier, "protocol_event")]
        actual = [(row["drpd_session_id"], row["drpd_frame"], row["raw_hex"]) for row in protocol]
    with CaptureReader(archive) as raw:
        expected = [(entry.session_id, entry.session_index, entry.record.raw_payload.hex())
                    for entry in raw if entry.record is not None]
    if not actual or actual != expected or capture_id != actual[0][0]:
        raise RuntimeError("真实原始捕获与综合记录不一致或没有新报文")
    a_second_pc = root / "restored"
    a_second_pc.mkdir()
    clone_settings = QSettings(str(a_second_pc / "gui.ini"), QSettings.Format.IniFormat)
    cloned = MainWindow(settings=clone_settings)
    try:
        with IntegratedTestStore(cloned.integrated_controller.store_path) as store:
            restored = package.restore(store, target)
            duplicate = package.restore(store, target)
            if restored != (identifier, True) or duplicate != (identifier, False):
                raise RuntimeError("会话导入与重复检测未通过")
            if existing != [tuple(row) for row in store.events(identifier)]:
                raise RuntimeError("跨工作目录导入后的采样或相对时间不一致")
        cloned.workspace_manager.select(2)
        cloned.show()
        replay = cloned.integrated_workspace
        replay.history_button.setChecked(True)
        wait_for(replay.history.open_button.isEnabled, "导入会话未显示在历史列表")
        replay.history.open_button.click()
        replay.position.setValue(replay.SLIDER_STEPS)
        def shows_tail():
            count = replay.event_list.topLevelItemCount()
            if not count:
                return False
            event = replay.event_list.topLevelItem(count-1).data(0, Qt.ItemDataRole.UserRole)
            return event[2]["drpd_frame"] == actual[-1][1]

        wait_for(shows_tail, "回放尾批未显示")
        replay.event_list.setCurrentItem(replay.event_list.topLevelItem(replay.event_list.topLevelItemCount()-1))
        selection = replay.event_list.currentItem().data(0, Qt.ItemDataRole.UserRole)
        if selection[2]["drpd_frame"] != actual[-1][1] or selection[2]["raw_hex"] != actual[-1][2]:
            raise RuntimeError("回放位置与最后一帧原始记录不一致")
    finally:
        cloned.hide()
        cloned.close()
        wait_for(lambda: not cloned._workers_running(), "离线回放窗口未能退出")

    workspace.session_name.setText("断线恢复演练")
    wait_for(workspace.start_button.isEnabled, "不能启动断线演练")
    workspace.start_button.click()
    wait_for(lambda: controller.state == "RECORDING", "断线演练未启动")
    _delay(1500)
    load.disconnect_device()
    wait_for(lambda: controller.state == "FAILED" and drpd.state.capture_drained, "断线演练未标为失败并停止捕获")
    with IntegratedTestStore(controller.store_path) as store:
        failure = store.session(controller.session_id)
    load.connect_to(args.load_port)
    wait_for(lambda: load.is_connected, "断线演练后无法重新连接负载")
    return {"seconds": elapsed, "load": electrical, "drpd": bus, "session": manifest["session"],
            "files": manifest["files"], "counts": manifest["counts"], "last_pd_frame": actual[-1][1],
            "pd_messages": dict(Counter(row["label"] for row in protocol)), "pd_crc": dict(Counter(row["crc"] for row in protocol)),
            "inquiry_seconds": inquiries, "capture_state": asdict(state), "queue_peak": queue_peak,
            "archive_and_events_match": True, "roundtrip_and_replay_match": True, "software_disconnect": failure,
            "ui_20ms_max_gap_ms": peak_gap * 1000, "peak_working_set_bytes": peak_working_set(), "device_errors": errors,
            "contract": contract, "target_seconds": args.seconds, "resource_checkpoints": inspection}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("load_port")
    parser.add_argument("drpd_port")
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=int, default=300)
    parser.add_argument("--physical-unplug", action="store_true")
    parser.add_argument("--long-acceptance", action="store_true")
    args = parser.parse_args()
    if args.seconds <= 4 or args.load_port.casefold() == args.drpd_port.casefold():
        parser.error("请提供两个不同的设备端口和至少 5 秒的采集时间")
    if args.long_acceptance and (args.seconds < 600 or args.physical_unplug):
        parser.error("P8 长采须独立运行至少 600 秒")
    root = args.output.resolve()
    root.mkdir(parents=True)
    app = QApplication([])
    window = MainWindow(settings=QSettings(str(root / "gui.ini"), QSettings.Format.IniFormat))
    try:
        result = baseline(window, root, args)
    finally:
        began = monotonic()
        window.hide()
        window.close()
        wait_for(lambda: not window._workers_running(), "正式工作区退出超时", 60)
        app.processEvents()
    result["released"] = not window.device.transport.is_open and not window.pd_workspace.device.running
    result["exit_seconds"] = monotonic() - began
    result["local_time"] = datetime.now().astimezone().isoformat()
    (root / "acceptance.json").write_text(json.dumps(result, default=str, ensure_ascii=False, indent=2), encoding="utf-8")
    report({"phase": "completed", "output": str(root), "captures": result.get("counts"), "released": result["released"]})


if __name__ == "__main__":
    main()
