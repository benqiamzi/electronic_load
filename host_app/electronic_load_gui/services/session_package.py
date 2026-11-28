import csv
from datetime import datetime, timezone
from hashlib import sha256
from io import TextIOWrapper
import json
from math import isfinite
from pathlib import Path
import re
from zipfile import ZIP_DEFLATED, ZipFile

from .. import __version__
from .analysis_service import AnalysisService
from .capture_file import FORMAT as CAPTURE_FORMAT, VERSION as CAPTURE_VERSION, CaptureReader, atomic_output
from .log_service import Annotation, LogService


FORMAT = "electronic-load-drpd-session"
VERSION = 1
MANIFEST = "manifest.json"
RAW = "capture/raw.drpd"
SAMPLES = "telemetry/samples.csv"
ANNOTATIONS = "annotations/annotations.json"
DEVICE = "metadata/device.json"
_MIB = 1024 * 1024
_LIMITS = {MANIFEST: _MIB, RAW: 2 * 1024 * _MIB, SAMPLES: 512 * _MIB, ANNOTATIONS: 32 * _MIB, DEVICE: _MIB}
_FLOAT_FIELDS = ("voltage", "current", "dut_cc1", "dut_cc2", "usds_cc1", "usds_cc2",
                 "adc_reference", "ground_reference", "current_reference")
_SAMPLE_FIELDS = ("timestamp_us", "received_at", *_FLOAT_FIELDS, "elapsed_us", "charge_mah", "energy_mwh")
_SESSION_ID = re.compile(r"[0-9a-f]{32}")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _check_cancelled(cancelled):
    if cancelled():
        raise InterruptedError("会话包操作已取消")


def _digest(archive, name, cancelled):
    digest = sha256()
    size = 0
    with archive.open(name) as member:
        while chunk := member.read(256 * 1024):
            _check_cancelled(cancelled)
            size += len(chunk)
            _require(size <= _LIMITS[name], f"会话包成员过大：{name}")
            digest.update(chunk)
    return {"sha256": digest.hexdigest(), "size": size}


def _utc(value):
    _require(isinstance(value, str) and 0 < len(value) <= 64, "会话时间格式无效")
    timestamp = datetime.fromisoformat(value)
    _require(timestamp.utcoffset() is not None, "会话时间缺少时区")
    return timestamp.astimezone(timezone.utc)


def _read_manifest(archive, cancelled):
    entries = archive.infolist()
    _require(len(entries) == len(_LIMITS) and {entry.filename for entry in entries} == _LIMITS.keys(),
             "会话包成员清单不符")
    for entry in entries:
        _require(0 < entry.file_size <= _LIMITS[entry.filename], f"会话包成员大小无效：{entry.filename}")
    manifest = json.loads(archive.read(MANIFEST))
    _require(isinstance(manifest, dict) and manifest.get("format") == FORMAT
             and type(manifest.get("version")) is int and manifest["version"] == VERSION, "会话包格式或版本不受支持")
    session = manifest.get("session_id")
    _require(isinstance(session, str) and _SESSION_ID.fullmatch(session), "会话 ID 无效")
    started = _utc(manifest.get("started_at"))
    if manifest.get("ended_at") is not None:
        _require(_utc(manifest["ended_at"]) >= started, "结束时间早于开始时间")
    for key in ("software_version", "firmware_version", "device_identity"):
        _require(isinstance(manifest.get(key), str), f"会话属性无效：{key}")
    counts = manifest.get("counts")
    _require(isinstance(counts, dict) and set(counts) == {"records", "samples", "annotations"}
             and all(type(count) is int and count >= 0 for count in counts.values()), "会话计数无效")
    files = manifest.get("files")
    _require(isinstance(files, dict) and set(files) == (_LIMITS.keys() - {MANIFEST}), "清单中的文件项不符")
    for name, expected in files.items():
        _require(expected == _digest(archive, name, cancelled), f"会话包校验失败：{name}")
    _require(manifest.get("raw_sha256") == files[RAW]["sha256"], "原始捕获摘要不一致")
    return manifest


class SessionPackage:
    """Portable snapshot of one history session and its annotations."""

    def export(self, history: LogService, session: str, path: Path, cancelled=lambda: False):
        _require(_SESSION_ID.fullmatch(session), "会话 ID 无效")
        _require(path.resolve() != history.path.resolve(), "请选择与历史库不同的目标文件")
        with atomic_output(path, mode="w+b") as output:
            with history.db:
                history.db.execute("BEGIN")
                started, ended, metadata = history.session(session)
                device = {**metadata, "session_id": session}
                with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
                    with archive.open(RAW, "w", force_zip64=True) as member:
                        records = history.write_raw(session, member, device, cancelled)
                    samples = self._write_samples(archive, history, session, cancelled)
                    annotations = self._write_annotations(archive, history, session, records, cancelled)
                    archive.writestr(DEVICE, _json(device))
            with ZipFile(output, "a", compression=ZIP_DEFLATED) as archive:
                files = {name: _digest(archive, name, cancelled) for name in (RAW, SAMPLES, ANNOTATIONS, DEVICE)}
                archive.writestr(MANIFEST, _json({
                    "format": FORMAT, "version": VERSION, "session_id": session,
                    "software_version": __version__, "firmware_version": device.get("firmware_version", ""),
                    "device_identity": device.get("device_identity", ""),
                    "started_at": started, "ended_at": ended,
                    "exported_at": datetime.now(timezone.utc).isoformat(),
                    "counts": {"records": records, "samples": samples, "annotations": annotations},
                    "raw_sha256": files[RAW]["sha256"], "files": files,
                }))
            with ZipFile(output) as archive:
                return _read_manifest(archive, cancelled)

    @staticmethod
    def _write_samples(archive, history, session, cancelled):
        count = 0
        with archive.open(SAMPLES, "w", force_zip64=True) as member, TextIOWrapper(member, newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=_SAMPLE_FIELDS)
            writer.writeheader()
            for sample in history.session_samples(session):
                _check_cancelled(cancelled)
                writer.writerow(sample)
                count += 1
        return count

    @staticmethod
    def _write_annotations(archive, history, session, records, cancelled):
        count = 0
        with archive.open(ANNOTATIONS, "w") as member:
            member.write(b"[")
            rows = history.db.execute(
                "SELECT frame, flagged, note FROM annotations WHERE session = ? AND frame BETWEEN 1 AND ? ORDER BY frame",
                (session, records),
            )
            for row in rows:
                _check_cancelled(cancelled)
                if count:
                    member.write(b",")
                member.write(_json({"frame": row["frame"], "flagged": bool(row["flagged"]), "note": row["note"]}))
                count += 1
            member.write(b"]")
        return count

    def restore(self, history: LogService, path: Path, cancelled=lambda: False):
        with ZipFile(path) as archive:
            manifest = _read_manifest(archive, cancelled)
            session = manifest["session_id"]
            metadata = json.loads(archive.read(DEVICE))
            _require(isinstance(metadata, dict) and metadata.get("session_id") == session, "会话设备信息不一致")
            for key in ("device_identity", "firmware_version"):
                _require(metadata.get(key, "") == manifest[key], "清单与设备信息不一致")
            counts = manifest["counts"]
            annotations = self._read_annotations(archive, counts, cancelled)
            with CaptureReader.from_native(archive.open(RAW), archive.getinfo(RAW).file_size) as reader:
                _require(reader.metadata == {**metadata, "format": CAPTURE_FORMAT, "version": CAPTURE_VERSION},
                         "原始捕获与会话设备信息不一致")
                history.restore_session(
                    session, _utc(manifest["started_at"]).isoformat(),
                    _utc(manifest["ended_at"]).isoformat() if manifest.get("ended_at") else None, metadata,
                    self._records(reader, session, counts["records"], cancelled),
                    self._samples(archive, counts["samples"], cancelled), annotations,
                )
        return manifest

    @staticmethod
    def _records(reader, session, expected, cancelled):
        analysis = AnalysisService()
        count = 0
        for entry in reader:
            _check_cancelled(cancelled)
            count += 1
            _require(count <= expected and entry.record is not None, "原始捕获记录数或会话边界无效")
            yield analysis.consume(count, entry.record, entry.provenance, session, count)
        _require(count == expected, "原始捕获记录数不符")

    @staticmethod
    def _samples(archive, expected, cancelled):
        count = 0
        last_time = -1
        with archive.open(SAMPLES) as member, TextIOWrapper(member, newline="", encoding="utf-8") as file:
            reader = csv.DictReader(file, strict=True)
            _require(tuple(reader.fieldnames or ()) == _SAMPLE_FIELDS, "模拟采样 CSV 字段无效")
            for row in reader:
                _check_cancelled(cancelled)
                count += 1
                _require(count <= expected and None not in row and None not in row.values(), "模拟采样 CSV 行无效")
                for key, maximum in (("timestamp_us", 2**64), ("elapsed_us", 2**64),
                                     ("charge_mah", 2**32), ("energy_mwh", 2**32)):
                    text = row[key]
                    _require(text.isascii() and text.isdecimal() and len(text) <= 20 and int(text) < maximum,
                             f"模拟采样计数无效：{key}")
                    row[key] = int(text)
                _require(last_time < row["timestamp_us"], "模拟采样时间未严格递增")
                last_time = row["timestamp_us"]
                _utc(row["received_at"])
                for key in _FLOAT_FIELDS:
                    row[key] = float(row[key])
                    _require(isfinite(row[key]), f"模拟采样数值无效：{key}")
                yield row
        _require(count == expected, "模拟采样数不符")

    @staticmethod
    def _read_annotations(archive, counts, cancelled):
        rows = json.loads(archive.read(ANNOTATIONS))
        _require(isinstance(rows, list) and len(rows) == counts["annotations"], "标注数不符")
        frames = set()
        for row in rows:
            _check_cancelled(cancelled)
            _require(isinstance(row, dict) and type(row.get("frame")) is int
                     and 1 <= row["frame"] <= counts["records"] and row["frame"] not in frames
                     and type(row.get("flagged")) is bool and isinstance(row.get("note"), str), "标注数据无效")
            frame = row["frame"]
            frames.add(frame)
            yield frame, Annotation(row["flagged"], row["note"])
