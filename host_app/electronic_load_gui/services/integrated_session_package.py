import csv
from datetime import datetime
from hashlib import sha256
from heapq import merge
from io import TextIOWrapper
from itertools import zip_longest
import json
from math import isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from .capture_file import atomic_output
from .integrated_test_recorder import verify_capture
from .integrated_test_store import check_cancelled, json_text, writer_lock
from .log_service import LogService
from .prototype_session_recorder import CSV_FIELDS, DRPD_CSV, LOAD_CSV
from .session_package import SessionPackage


FORMAT = "electronic-load-integrated-session"
VERSION = 1
MANIFEST = "manifest.json"
LOAD = "load/measurements.csv"
TELEMETRY = "usb_pd/telemetry.csv"
CAPTURE = "usb_pd/session.drpd-session"
TIMELINE = "events/timeline.jsonl"
CSV_CONTENT = {LOAD: ("electronic_load", "measurement", CSV_FIELDS[LOAD_CSV]),
               TELEMETRY: ("drpd", "analog_sample", CSV_FIELDS[DRPD_CSV])}
CSV_PREFIX = ("sequence", "offset_ns", "timestamp_utc", "device_timestamp_us")
LIMITS = {MANIFEST: 1024 ** 2, LOAD: 512 * 1024 ** 2, TELEMETRY: 512 * 1024 ** 2,
          CAPTURE: 512 * 1024 ** 2, TIMELINE: 2 * 1024 ** 3}
INT_FIELDS = {"elapsed_us", "charge_mah", "energy_mwh"}
EVENT_TYPES = {"system": {"session_started", "capture_started", "stop_requested", "session_stopped", "error"},
               "electronic_load": {"device_status", "error"},
               "drpd": {"device_status", "error", "protocol_event"}}
PD_FIELDS = ("label", "message_name", "sop", "crc", "time_source", "drpd_session_id", "raw_hex")


def _require(condition, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def _utc(value: str) -> str:
    time = datetime.fromisoformat(value)
    _require(time.utcoffset() is not None and time.utcoffset().total_seconds() == 0, "时间戳须使用 UTC")
    return value


def _natural(value, maximum=(1 << 63) - 1) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _digest(archive, name, cancelled) -> dict:
    digest = sha256()
    size = 0
    with archive.open(name) as file:
        while data := file.read(1024 * 1024):
            check_cancelled(cancelled)
            digest.update(data)
            size += len(data)
    return {"size_bytes": size, "sha256": digest.hexdigest()}


def _manifest(archive, cancelled) -> dict:
    infos = archive.infolist()
    _require(len(infos) == len(LIMITS) and {info.filename for info in infos} == set(LIMITS), "会话包文件清单不受支持")
    for info in infos:
        _require(0 <= info.file_size <= LIMITS[info.filename], f"会话包文件大小超出限制，{info.filename}")
    manifest = json.loads(archive.read(MANIFEST))
    _require(isinstance(manifest, dict) and manifest.get("format") == FORMAT
             and type(manifest.get("version")) is int and manifest["version"] == VERSION
             and manifest.get("timebase") == "relative_monotonic_ns", "综合会话包格式或版本不受支持")
    session = manifest["session"]
    metadata = session["metadata"]
    _require(set(session) == {"id", "name", "started_at", "ended_at", "duration_ns", "status", "metadata",
                              "capture_id", "received", "written", "dropped", "last_sequence", "reason"},
             "会话元数据字段不匹配")
    _require(_id(session["id"]) and _id(session["capture_id"]) and session["id"] == metadata["session_id"],
             "会话或 DRPD 子会话 ID 不一致")
    _require(isinstance(session["name"], str) and 0 < len(session["name"]) <= 120 and session["name"] == metadata["name"]
             and _utc(session["started_at"]) == metadata["started_at"] and _utc(session["ended_at"]), "会话名称或 UTC 时间无效")
    gain = metadata["load_display_calibration"]["current_gain"]
    _require(type(gain) in (int, float) and isfinite(gain) and gain > 0
             and set(metadata["devices"]) == {"electronic_load", "drpd"}
             and all(isinstance(item, dict) for item in metadata["devices"].values()), "设备或校准元数据无效")
    _require(session["status"] == "FINALIZED" and session["reason"] == "" and session["dropped"] == 0
             and _natural(session["duration_ns"]) and _natural(session["written"])
             and session["last_sequence"] == session["received"] == session["written"], "会话状态或计数无效")
    files = manifest["files"]
    counts = manifest["counts"]
    _require(set(files) == set(LIMITS) - {MANIFEST} and set(counts) == {LOAD, TELEMETRY, TIMELINE}
             and all(_natural(value) for value in counts.values()) and sum(counts.values()) == session["written"],
             "会话包的记录数或文件清单无效")
    for name, expected in files.items():
        _require(_digest(archive, name, cancelled) == expected, f"文件校验失败，{name}")
    return manifest


def _row_values(sequence, offset, timestamp, device_time, session) -> tuple:
    _require(_natural(sequence) and sequence > 0 and _natural(offset, session["duration_ns"]), "序号或相对时间无效")
    if device_time is not None:
        _require(_natural(device_time, (1 << 64) - 1), "设备原始时间无效")
    return sequence, offset, _utc(timestamp), str(device_time) if device_time is not None else None


def _rows(archive, name, session, count, cancelled):
    seen = 0
    with TextIOWrapper(archive.open(name), encoding="utf-8", newline="") as stream:
        if name in CSV_CONTENT:
            source, event_type, fields = CSV_CONTENT[name]
            reader = csv.DictReader(stream)
            _require(tuple(reader.fieldnames or ()) == (*CSV_PREFIX, *fields), f"采样列无效，{name}")
            for row in reader:
                check_cancelled(cancelled)
                _require(None not in row and all(value is not None for value in row.values()), f"采样记录列数异常，{name}")
                payload = {field: int(row[field]) if field in INT_FIELDS else float(row[field]) for field in fields}
                _require(all(_natural(value, (1 << 64) - 1) if field in INT_FIELDS else isfinite(value)
                             for field, value in payload.items()),
                         "测量数据不是有限值或累计量超出范围")
                values = _row_values(int(row["sequence"]), int(row["offset_ns"]), row["timestamp_utc"],
                                     int(row["device_timestamp_us"]) if row["device_timestamp_us"] else None, session)
                seen += 1
                yield (session["id"], *values, source, event_type, json_text(payload))
        else:
            for line in stream:
                check_cancelled(cancelled)
                row = json.loads(line)
                source, event_type, payload = row["source"], row["event_type"], row["payload"]
                _require(event_type in EVENT_TYPES.get(source, ()) and isinstance(payload, dict), "时间轴事件类型或内容无效")
                if event_type == "protocol_event":
                    _require(all(isinstance(payload.get(field), str) for field in PD_FIELDS)
                             and payload["drpd_session_id"] == session["capture_id"]
                             and _natural(payload.get("drpd_frame")) and payload["drpd_frame"] > 0,
                             "PD 报文摘要或原始帧引用无效")
                values = _row_values(row["sequence"], row["offset_ns"], row["timestamp_utc"], row["device_timestamp_us"], session)
                seen += 1
                yield (session["id"], *values, source, event_type, json_text(payload))
    _require(seen == count, f"文件记录数不一致，{name}")


def _events(archive, manifest, cancelled):
    session = manifest["session"]
    sources = [_rows(archive, key, session, manifest["counts"][key], cancelled) for key in (LOAD, TELEMETRY, TIMELINE)]
    last = None
    for sequence, last in enumerate(merge(*sources, key=lambda row: row[1]), 1):
        _require(last[1] == sequence, "事件序号不连续或有重复")
        if sequence == 1:
            _require(last[6] == "session_started" and last[2] == 0, "缺少会话起始事件")
        yield last
    _require(last is not None and last[1] == session["last_sequence"] and last[6] == "session_stopped", "缺少会话结束事件")
    stop = json.loads(last[7])
    _require(stop.get("drpd_session_id") == session["capture_id"] and stop.get("drpd_capture_drained") is True
             and stop.get("drpd_device_queue") == stop.get("drpd_pending") == 0, "缺少 DRPD 排空证据")


class IntegratedSessionPackage:
    """Transactional interchange for the versioned integrated session archive."""

    def export(self, store, session_id: str, target: Path, cancelled=lambda: False) -> dict:
        if target.resolve() == store.path.resolve():
            raise ValueError("请选择与会话库不同的导出文件")
        with store.db, atomic_output(target, mode="w+b") as output:
            store.db.execute("BEGIN")
            session = store.session(session_id)
            _require(session is not None and session["status"] == "FINALIZED", "请选择已完成的综合会话")
            with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
                counts = {name: self._write_rows(archive, store, session_id, name, cancelled) for name in (*CSV_CONTENT, TIMELINE)}
                with archive.open(CAPTURE, "w", force_zip64=True) as member:
                    store.copy_capture(session_id, member, cancelled)
            with ZipFile(output, "a", compression=ZIP_DEFLATED) as archive:
                values = {"format": FORMAT, "version": VERSION, "timebase": "relative_monotonic_ns", "session": session,
                          "counts": counts, "files": {name: _digest(archive, name, cancelled)
                                                       for name in (*CSV_CONTENT, TIMELINE, CAPTURE)}}
                archive.writestr(MANIFEST, json_text(values))
            with ZipFile(output) as archive:
                result = _manifest(archive, cancelled)
                for _ in _events(archive, result, cancelled):
                    pass
                return result

    def _write_rows(self, archive, store, session_id, name, cancelled) -> int:
        count = 0
        with TextIOWrapper(archive.open(name, "w", force_zip64=True), encoding="utf-8", newline="") as stream:
            if name in CSV_CONTENT:
                _, kind, fields = CSV_CONTENT[name]
                writer = csv.writer(stream)
                writer.writerow((*CSV_PREFIX, *fields))
                for row in store.events(session_id, kind):
                    check_cancelled(cancelled)
                    payload = json.loads(row["payload"])
                    writer.writerow([row[field] for field in CSV_PREFIX] + [payload[field] for field in fields])
                    count += 1
            else:
                for row in store.events(session_id, "timeline"):
                    check_cancelled(cancelled)
                    value = {key: row[key] for key in (*CSV_PREFIX, "source", "event_type")}
                    if value["device_timestamp_us"] is not None:
                        value["device_timestamp_us"] = int(value["device_timestamp_us"])
                    value["payload"] = json.loads(row["payload"])
                    stream.write(json_text(value) + "\n")
                    count += 1
        return count

    def restore(self, store, path: Path, cancelled=lambda: False) -> tuple[str, bool]:
        with ZipFile(path) as archive, TemporaryDirectory(dir=store.path.parent, prefix="itest-import-") as folder:
            manifest = _manifest(archive, cancelled)
            session = manifest["session"]
            capture = Path(folder) / "child.drpd-session"
            with archive.open(CAPTURE) as source, capture.open("wb") as target:
                while data := source.read(1024 * 1024):
                    check_cancelled(cancelled)
                    target.write(data)
            with LogService(Path(folder) / "child.sqlite3") as child_store:
                child = SessionPackage().restore(child_store, capture, cancelled)
                _require(child["session_id"] == session["capture_id"] and child["ended_at"], "DRPD 子会话尚未结束或标识不一致")
            protocol = ({"payload": row[7]} for row in _events(archive, manifest, cancelled) if row[6] == "protocol_event")
            verify_capture(capture, session["capture_id"], protocol, cancelled)
            return self._commit(store, archive, manifest, capture, cancelled)

    @staticmethod
    def _commit(store, archive, manifest, capture, cancelled) -> tuple[str, bool]:
        lock = writer_lock(store.path)
        if not lock.tryLock(0):
            raise ValueError("综合会话库正在写入，请在记录结束后导入")
        try:
            return IntegratedSessionPackage._import_rows(store, archive, manifest, capture, cancelled)
        finally:
            lock.unlock()

    @staticmethod
    def _import_rows(store, archive, manifest, capture, cancelled) -> tuple[str, bool]:
        session = manifest["session"]
        session_id = session["id"]
        rows = _events(archive, manifest, cancelled)
        with store.db:
            store.db.execute("BEGIN IMMEDIATE")
            existing = store.session(session_id)
            if existing is not None:
                _require(existing == session and store.capture_digest(session_id) == manifest["files"][CAPTURE]["sha256"],
                         "同一会话 ID 已存在，内容不同")
                for previous, incoming in zip_longest(store.events(session_id), rows):
                    _require(previous is not None and tuple(previous) == incoming, "同一会话 ID 已存在，内容不同")
                return session_id, False
            store.db.execute("""INSERT INTO sessions(id,name,started_at,ended_at,duration_ns,status,metadata,
                             capture_id,received,written,dropped,last_sequence,reason)
                             VALUES (:id,:name,:started_at,:ended_at,:duration_ns,:status,:metadata,
                             :capture_id,:received,:written,:dropped,:last_sequence,:reason)""",
                             {**session, "metadata": json_text(session["metadata"])})
            store.append(rows)
            store.put_capture(session_id, capture, cancelled)
            check_cancelled(cancelled)
        return session_id, True
