import argparse
from hashlib import file_digest
import json
from pathlib import Path
from queue import Empty
from threading import Event

from PySide6.QtCore import QLockFile

from .capture_file import atomic_output
from .integrated_session_package import IntegratedSessionPackage
from .integrated_test_store import IntegratedTestStore, json_text, utc_now
from .prototype_session_recorder import QueuedSessionRecorder


UNCONFIRMED_ACTION = "请在台架核对电子负载输入关闭及待机电流。若无法取得可靠读回，先切断台架供电再检查。"
THERMAL_LIMITATION = "当前台架未装配板载热敏电阻。板载温度采样和过温自动保护未纳入本次实机测试。"
REPORT_OUTCOMES = {"PASSED": "PASS", "FAILED": "FAIL", "CANCELLED": "ABORTED", "INTERRUPTED": "INTERRUPTED"}


def _lock(path: Path) -> QLockFile:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + ".automation.lock")
    lock.setStaleLockTime(0)
    return lock


def _recover(store) -> None:
    with store.db:
        store.db.execute("UPDATE automation_runs SET status='INTERRUPTED', ended_at=?, result=? WHERE status='RUNNING'",
                         (utc_now(), json_text({"reason": "应用上次退出时测试未结束", "shutdown": "未确认"})))


def recent_runs(path: Path) -> list[dict]:
    with IntegratedTestStore(path) as store:
        lock = _lock(path)
        if lock.tryLock(0):
            try:
                _recover(store)
            finally:
                lock.unlock()
        return [dict(row) for row in store.db.execute("SELECT * FROM automation_runs ORDER BY started_at DESC, id DESC LIMIT 100")]


def _assessment(run, events, session_package):
    execution = REPORT_OUTCOMES.get(run["status"], "INCOMPLETE")
    result = run["result"]
    issues = []
    if result.get("shutdown") != "已确认关闭":
        issues.append("输入关闭与待机电流未确认")
    if run["session_id"] and not session_package:
        issues.append("综合会话包不完整")
    if result.get("journal_reason") or result.get("journal_dropped"):
        issues.append("执行记录写入异常或有缺失")
    if execution == "PASS":
        expected_steps = {item["id"] for item in run["metadata"]["plan"]["steps"]}
        passed_steps = {row["payload"]["id"] for row in events
                        if row["kind"] == "step" and row["payload"]["state"] == "PASSED"}
        if not run["session_id"] or expected_steps != passed_steps:
            issues.append("通过所需的会话或步骤证据不全")
        if not any(event["kind"] == "shutdown" and event["payload"].get("input_enabled") is False
                   and event["payload"].get("measurement", {}).get("sequence") is not None for event in events):
            issues.append("关断缺少可定位的电流样本")
    assessment = {"execution_status": execution, "missing_evidence": issues}
    if run.get("metadata", {}).get("plan", {}).get("mode") == "spr_cc":
        plan = next((event["payload"] for event in events if event["kind"] == "spr_plan"), {})
        planned = [(item["request"]["pdo"]["position"], item["request"]["voltage_mv"], round(amps * 10000))
                   for item in plan.get("load_targets", ()) for amps in item["amps"]]
        measured = [(event["payload"]["request"]["pdo"]["position"], event["payload"]["request"]["voltage_mv"],
                     round(event["payload"]["setpoint_a"] * 10000))
                    for event in events if event["kind"] == "spr_load_point"]
        if execution == "PASS" and (not planned or sorted(planned) != sorted(measured)):
            issues.append("计划恒流点缺少完整测量或关断证据")
        assessment["electrical_coverage"] = {
            "status": "LIMITED" if execution == "PASS" and not issues else "INCONCLUSIVE",
            "completed_load_points": len(measured), "planned_load_points": len(planned),
            "protocol_only_points": sum(event["kind"] == "spr_point" and not event["payload"]["restore"]
                                        and not event["payload"].get("planned_load_points_a") for event in events),
        }
    assessment["status"] = "INCOMPLETE" if issues and execution != "INTERRUPTED" else execution
    return assessment


def _report_text(report) -> str:
    test = report["run"]
    result = test["result"]
    metadata = test["metadata"]
    rows = ["# 综合自动测试报告", "", f"- 方案 `{metadata['plan']['name']}`",
            f"- 方案版本 `{metadata['plan']['version']}`，SHA-256 `{metadata['plan_sha256']}`",
            f"- 运行 `{test['id']}`，会话 `{test['session_id'] or '未建立'}`",
            f"- 开始 `{test['started_at']}`，结束 `{test['ended_at'] or '未完成'}`",
            f"- 验收结论 **{report['assessment']['status']}**，执行结果 **{report['assessment']['execution_status']}**",
            f"- 输入关闭状态 **{result.get('shutdown', '未确认')}**", ""]
    for entry in (result.get("reason"), report["manual_action"], report.get("archive_note"), *report["limitations"]):
        if entry:
            rows.extend((entry, ""))
    for missing in report["assessment"]["missing_evidence"]:
        rows.append(f"- {missing}")
    coverage = report["assessment"].get("electrical_coverage")
    if coverage:
        rows.extend((f"- 电气覆盖 **{coverage['status']}**。完成 {coverage['completed_load_points']}/"
                     f"{coverage['planned_load_points']} 个恒流点，{coverage['protocol_only_points']} 个电压点仅验证协商及空载 VBUS。", ""))
    if report["session_package"]:
        package = report["session_package"]
        rows.extend((f"会话包 `{package['file']}` 的 SHA-256 为 `{package['sha256']}`。", ""))
    rows.extend(("## 设备与预检", ""))
    for event in report["events"]:
        if event["kind"] == "preflight":
            rows.extend((f"- {json_text(event['payload'])}", ""))
    rows.extend(("## 步骤与证据", ""))
    for event in report["events"]:
        kind, payload = event["kind"], event["payload"]
        if kind == "step":
            line = f"`{payload['id']}` · **{payload['state']}**"
            evidence = payload.get("evidence", {})
            if "frame" in evidence:
                line += f" · DRPD 报文 `{evidence['message']}` 帧号 `{evidence['frame']}`"
            elif "samples" in evidence:
                for source, samples in evidence["samples"].items():
                    volts = [sample["voltage_v"] for sample in samples]
                    amps = [sample["current_a"] for sample in samples]
                    line += (f" · {source} {len(samples)} 条，{min(volts):.4f}–{max(volts):.4f} V，"
                             f"{min(amps):.4f}–{max(amps):.4f} A，序号 {samples[0]['sequence']}–{samples[-1]['sequence']}")
            elif evidence:
                line += f" · {json_text(evidence)}"
            if payload.get("reason"):
                line += f" · {payload['reason']}"
        elif kind == "spr_point":
            request = payload["request"]
            pdo = request["pdo"]
            frames = "、".join(f"{name} #{frame}" for name, frame in payload["protocol"]["frames"])
            volts = [sample["voltage_v"] for sample in payload["samples"]["electronic_load"]]
            purpose = "恢复" if payload["restore"] else "通过"
            line = (f"{purpose} · PDO {pdo['position']} {pdo['kind']} · {request['voltage_mv'] / 1000:g} V · "
                    f"请求 {request['current_ma']} mA · 实测 {min(volts):.3f}–{max(volts):.3f} V · {frames}")
        elif kind == "spr_load_point":
            pdo = payload["request"]["pdo"]
            samples = payload["samples"]["electronic_load"]
            volts = [sample["voltage_v"] for sample in samples]
            amps = [sample["current_a"] for sample in samples]
            power = [sample["power_w"] for sample in samples]
            line = (f"带载通过 · PDO {pdo['position']} {pdo['kind']} · 设定 {payload['setpoint_a'] * 1000:g} mA · "
                    f"实测 {min(volts):.3f}–{max(volts):.3f} V、{min(amps) * 1000:.1f}–{max(amps) * 1000:.1f} mA、"
                    f"{min(power):.3f}–{max(power):.3f} W · 关断样本 #{payload['shutdown']['measurement']['sequence']}")
        elif kind == "spr_plan":
            skipped = "、".join(f"PDO {pdo['position']} {pdo['kind']}" for pdo in payload["skipped"])
            line = f"计划 {len(payload['targets'])} 个空载协商点" + (f" · 跳过 {skipped}" if skipped else "")
        elif kind in ("request", "reply", "shutdown", "capture", "failure"):
            line = f"{kind} · {json_text(payload)}"
        else:
            continue
        rows.append(f"- `{event['offset_ns'] / 1e9:.3f} s` · {line}")
    return "\n".join(rows) + "\n"


def _export_report(store: IntegratedTestStore, identifier: str, destination: Path) -> tuple[Path, str]:
    header = store.db.execute("SELECT * FROM automation_runs WHERE id = ?", (identifier,)).fetchone()
    if header is None or header["status"] == "RUNNING":
        raise ValueError("自动测试仍在运行或记录不存在")
    run = {**dict(header), "metadata": json.loads(header["metadata"]), "result": json.loads(header["result"])}
    events = [{**dict(row), "payload": json.loads(row["payload"])} for row in store.db.execute(
        "SELECT sequence,offset_ns,timestamp_utc,kind,payload FROM automation_events WHERE run_id = ? ORDER BY sequence",
        (identifier,))]
    package = None
    notes = ""
    destination.mkdir(parents=True, exist_ok=True)
    session = store.session(run["session_id"]) if run["session_id"] else None
    if session and session["status"] == "FINALIZED":
        try:
            archive = destination / f"{identifier}.itest-session"
            IntegratedSessionPackage().export(store, session["id"], archive)
            with archive.open("rb") as stream:
                package = {"file": archive.name, "sha256": file_digest(stream, "sha256").hexdigest()}
        except Exception as exc:
            notes = f"会话包导出失败，{exc}"
    else:
        notes = "本轮没有可导出的完整综合会话。"
    assessment = _assessment(run, events, package)
    report = {"format_version": 1, "run": run, "session": session, "session_package": package, "assessment": assessment,
              "limitations": [] if run["metadata"].get("simulated") else [THERMAL_LIMITATION],
              "manual_action": UNCONFIRMED_ACTION if run["result"].get("shutdown") == "未确认" else "",
              "archive_note": notes, "events": events}
    report_path = destination / f"{identifier}.json"
    for path, data in ((report_path, json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n"),
                       (destination / f"{identifier}.md", _report_text(report))):
        with atomic_output(path) as target:
            target.write(data.encode("utf-8"))
    return report_path, assessment["status"]


def export_report(store: IntegratedTestStore, identifier: str, destination: Path) -> Path:
    path, _ = _export_report(store, identifier, destination)
    return path


class AutomationJournal(QueuedSessionRecorder):
    """Write test actions independently of the live capture writer."""

    def __init__(self, database: Path, id_: str, header: dict, started_at: str) -> None:
        super().__init__(1024)
        self.database = database
        self.identifier = id_
        self.header = header
        self.started_at = started_at
        self.outcome = "FAILED"
        self.result = {}
        self.report_path = None
        self.acceptance_status = "INCOMPLETE"
        self.report_error = ""
        self._finished = Event()

    def finish(self, outcome: str, result: dict) -> None:
        self.outcome, self.result = outcome, result
        self.stop()
        self._finished.set()

    def _run(self) -> None:
        lock = None
        locked = False
        try:
            lock = _lock(self.database)
            locked = lock.tryLock(0)
            if not locked:
                raise ValueError("已有自动测试在使用会话库")
            with IntegratedTestStore(self.database) as store:
                self._write(store)
        except Exception as exc:
            self._fail_pending(f"自动测试记录写入失败，{exc}")
        finally:
            if locked:
                lock.unlock()
            self.done.set()

    def _write(self, store):
        identifier = self.identifier
        _recover(store)
        with store.db:
            store.db.execute("INSERT INTO automation_runs(id,started_at,status,metadata) VALUES (?,?,'RUNNING',?)",
                             (identifier, self.started_at, json_text(self.header)))
        self.ready.set()
        try:
            for first in self._events():
                batch = [first]
                for _ in range(63):
                    try:
                        batch.append(self._queue.get_nowait())
                    except Empty:
                        break
                with store.db:
                    store.db.executemany("INSERT INTO automation_events VALUES (?,?,?,?,?,?)", batch)
                    for entry in batch:
                        if entry[4] == "capture" and (session := json.loads(entry[5]).get("session_id")):
                            store.db.execute("UPDATE automation_runs SET session_id = ? WHERE id = ?", (session, identifier))
                self._committed(len(batch), batch[-1][1])
        except Exception as exc:
            self._fail_pending(f"自动测试事件无法写入，{exc}")
        self._finished.wait()
        reason = self.progress.reason
        status = "FAILED" if reason else self.outcome
        result = {**self.result, "journal_reason": reason, "journal_dropped": self.progress.dropped}
        with store.db:
            store.db.execute("UPDATE automation_runs SET ended_at=?,status=?,result=? WHERE id=?",
                             (utc_now(), status, json_text(result), identifier))
        try:
            self.report_path, self.acceptance_status = _export_report(
                store, identifier, self.database.parent / "automation_reports" / identifier)
        except Exception as exc:
            self.report_error = str(exc)


def main():
    parser = argparse.ArgumentParser(description="列出历史自动测试或重新生成其报告")
    parser.add_argument("database", type=Path)
    parser.add_argument("--run")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("综合 SQLite 库不存在")
    runs = recent_runs(args.database)
    if args.run:
        if args.output is None:
            parser.error("重新生成报告需要 --output")
        with IntegratedTestStore(args.database) as store:
            print(export_report(store, args.run, args.output))
    else:
        for run in runs:
            print(f"{run['id']}\t{run['status']}\t{run['started_at']}")


if __name__ == "__main__":
    main()
