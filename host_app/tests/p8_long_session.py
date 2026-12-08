"""Generate P8 long-capture evidence from the finalized bench run and its portable session."""

import argparse
from collections import defaultdict
from datetime import datetime
from hashlib import file_digest
import json
from pathlib import Path
from statistics import median

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

from electronic_load_gui.main_window import MainWindow
from electronic_load_gui.services.capture_file import atomic_output
from electronic_load_gui.services.integrated_session_package import IntegratedSessionPackage
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore
from integrated_dual_hardware import wait_for


def _timeline(rows, started_at):
    origin = datetime.fromisoformat(started_at)
    sources = defaultdict(list)
    batches = defaultdict(list)
    previous = {}
    backwards = defaultdict(int)
    for row in rows:
        kind = row["event_type"]
        if kind not in ("measurement", "analog_sample", "protocol_event"):
            continue
        relative = row["offset_ns"] / 1e9
        wall = (datetime.fromisoformat(row["timestamp_utc"]) - origin).total_seconds()
        if kind in previous and relative < previous[kind]:
            backwards[kind] += 1
        previous[kind] = relative
        sources[kind].append((relative, wall))
        if kind == "protocol_event":
            payload = json.loads(row["payload"])
            batches[payload["batch_token"]].append(relative)
    for source in ("measurement", "analog_sample", "protocol_event"):
        if not sources[source]:
            raise ValueError(f"长采缺少 {source} 记录")
    metrics = {}
    for kind, items in sources.items():
        offsets = [relative for relative, _ in items]
        gaps = [b - a for a, b in zip(offsets, offsets[1:])]
        utc_error_ms = [round((wall - relative) * 1000, 3) for relative, wall in items]
        metrics[kind] = {
            "count": len(items), "max_interval_ms": round(max(gaps, default=0) * 1000, 3),
            "median_interval_ms": round(median(gaps) * 1000, 3) if gaps else 0,
            "utc_minus_monotonic_ms": [min(utc_error_ms), max(utc_error_ms)],
            "utc_backward_steps": sum(b[1] < a[1] for a, b in zip(items, items[1:])),
        }
    return {"sources": metrics, "monotonic_backward_steps_by_stream": {kind: backwards[kind] for kind in sources},
            "protocol_batches": len(batches),
            "largest_batch_host_arrival_span_ms": round(max(max(items) - min(items) for items in batches.values()) * 1000, 3)}


def _replay(window, session, frames):
    workspace = window.integrated_workspace
    window.workspace_manager.select(2)
    window.show()
    workspace.history_button.setChecked(True)
    wait_for(workspace.history.open_button.isEnabled, "找不到跨目录导入的长采会话")
    workspace.history.open_button.click()
    wait_for(lambda: workspace._replay and workspace._replay["id"] == session["id"], "历史回放没有打开长采会话")
    check = []
    for position, row in zip(("首部", "中部", "尾部"), (frames[0], frames[len(frames) // 2], frames[-1])):
        candidates = []
        wanted = json.loads(row["payload"])
        workspace.position.setValue(round(workspace.SLIDER_STEPS * row["offset_ns"] / session["duration_ns"]))

        def find_frame():
            for index in range(workspace.event_list.topLevelItemCount()):
                item = workspace.event_list.topLevelItem(index)
                payload = item.data(0, Qt.ItemDataRole.UserRole)
                if payload[2]["drpd_frame"] == wanted["drpd_frame"]:
                    candidates.append(payload)
                    return True
            return False

        wait_for(find_frame, f"回放找不到{position}协议帧")
        selected = candidates[0]
        if selected[0][0] != row["offset_ns"] or selected[2] != wanted:
            raise ValueError(f"回放{position}的帧引用或原始数据不一致")
        samples = {kind: len(workspace._view_data[kind]) for kind in ("measurement", "analog_sample")}
        if min(samples.values()) <= 0:
            raise ValueError(f"回放{position}缺少双机采样")
        check.append({"position": position, "frame": wanted["drpd_frame"], "offset_ns": row["offset_ns"], **samples})
    return check


def analyze(root):
    summary = json.loads((root / "acceptance.json").read_text(encoding="utf-8"))
    target = summary.get("target_seconds", 600)
    if target < 600 or summary["seconds"] < target or summary["contract"]["voltage_v"] != 5:
        raise ValueError("未完成本轮固定 5 V 连续采集目标")
    identifier = summary["session"]["id"]
    archive = root / "dual-hardware.itest-session"
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    with IntegratedTestStore(root / "integrated-tests.sqlite3") as store:
        session = store.session(identifier)
        rows = list(store.events(identifier))
        if store.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("原始会话库 quick_check 失败")
    if session["status"] != "FINALIZED" or session["received"] != len(rows) or session["written"] != len(rows) or session["dropped"]:
        raise ValueError("实采条数、会话状态或丢失数异常")
    if [row["sequence"] for row in sorted(rows, key=lambda row: row["sequence"])] != list(range(1, len(rows) + 1)):
        raise ValueError("综合会话序号不连续")
    frames = [row for row in rows if row["event_type"] == "protocol_event"]
    stop_events = [json.loads(row["payload"]) for row in rows if row["event_type"] == "session_stopped"]
    if not stop_events or stop_events[-1] != {"drpd_session_id": session["capture_id"], "drpd_capture_drained": True,
                                               "drpd_device_queue": 0, "drpd_pending": 0}:
        raise ValueError("最终排空证据不足")
    raw = [json.loads(row["payload"]) for row in rows if row["event_type"] == "measurement"]
    if max(abs(sample["current_a"]) for sample in raw) > 0.05:
        raise ValueError("空载期间测得电流超出待机范围")
    restored = root / "p8-replay-check"
    restored.mkdir(exist_ok=True)
    settings = QSettings(str(restored / "ui.ini"), QSettings.Format.IniFormat)
    app = QApplication.instance() or QApplication([])
    window = MainWindow(settings=settings)
    try:
        with IntegratedTestStore(window.integrated_controller.store_path) as store:
            imported_id, _ = IntegratedSessionPackage().restore(store, archive)
            if imported_id != identifier or [tuple(row) for row in store.events(imported_id)] != [tuple(row) for row in rows]:
                raise ValueError("会话包导入记录不一致")
            if store.db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("恢复会话库 quick_check 失败")
        replay = _replay(window, session, frames)
    finally:
        window.hide()
        window.close()
        wait_for(lambda: not window._workers_running(), "回放工作区退出超时")
        app.processEvents()
    timeline = _timeline(sorted(rows, key=lambda row: row["sequence"]), session["started_at"])
    checkpoints = summary["resource_checkpoints"]
    return {"status": "PASS", "session_id": identifier, "capture_id": session["capture_id"], "records": len(rows),
            "elapsed_seconds": summary["seconds"], "target_seconds": target, "package_sha256": digest,
            "replay": replay, "timeline": timeline,
            "peak_commit_latency_ms": max(row["peak_commit_latency_ms"] for row in checkpoints)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = analyze(args.root)
    serialized = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output:
        with atomic_output(args.output) as stream:
            stream.write(serialized.encode("utf-8"))
    print(serialized, end="")


if __name__ == "__main__":
    main()
