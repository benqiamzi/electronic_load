from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import json
import os
from shutil import disk_usage
import sqlite3
from tempfile import mkstemp

from .analysis_service import AnalysisEvent, event_state
from .capture_file import FORMAT, VERSION, _json_line, atomic_output


_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, started TEXT NOT NULL, metadata TEXT NOT NULL, ended TEXT
);
CREATE TABLE IF NOT EXISTS records (
    session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    frame INTEGER NOT NULL, timestamp TEXT NOT NULL, sender TEXT NOT NULL, receiver TEXT NOT NULL,
    sop TEXT NOT NULL, message TEXT NOT NULL, crc TEXT NOT NULL, state TEXT NOT NULL,
    event_type TEXT NOT NULL, diagnostics TEXT NOT NULL, payload BLOB NOT NULL, cycle REAL,
    provenance TEXT NOT NULL DEFAULT 'real',
    PRIMARY KEY (session, frame)
);
CREATE INDEX IF NOT EXISTS records_time ON records (session, timestamp, frame);
CREATE TABLE IF NOT EXISTS samples (
    session TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    timestamp TEXT NOT NULL, received TEXT NOT NULL, voltage REAL NOT NULL, current REAL NOT NULL, sample TEXT NOT NULL,
    PRIMARY KEY (session, timestamp)
);
CREATE TABLE IF NOT EXISTS annotations (
    session TEXT NOT NULL, frame INTEGER NOT NULL, flagged INTEGER NOT NULL, note TEXT NOT NULL,
    PRIMARY KEY (session, frame)
);
"""
_BASE_COLUMNS = {
    "sessions": ("id", "started", "metadata"),
    "records": ("session", "frame", "timestamp", "sender", "receiver", "sop", "message", "crc",
                "state", "event_type", "diagnostics", "payload", "cycle"),
    "samples": ("session", "timestamp", "received", "voltage", "current", "sample"),
    "annotations": ("session", "frame", "flagged", "note"),
}


@dataclass(frozen=True, slots=True)
class Annotation:
    flagged: bool = False
    note: str = ""


def timestamp_key(value: int) -> str:
    return f"{value:020d}"


class LogService:
    """Persist history on worker-owned SQLite connections."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=2)
        self.db.row_factory = sqlite3.Row
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2):
                raise ValueError(f"历史日志数据库版本 {version} 不受支持")
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.execute("PRAGMA trusted_schema = OFF")
            if version < 2:
                self.db.execute("PRAGMA journal_mode = WAL")
                self._upgrade()
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        self.db.close()

    def _upgrade(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                for statement in _SCHEMA.strip().rstrip(";").split(";"):
                    self.db.execute(statement)
            elif version == 1:
                self.db.execute("ALTER TABLE sessions ADD COLUMN ended TEXT")
                self.db.execute("ALTER TABLE records ADD COLUMN provenance TEXT NOT NULL DEFAULT 'real'")
            self.db.execute("PRAGMA user_version = 2")

    def start(self, session: str, metadata: dict):
        with self.db:
            self.db.execute("INSERT INTO sessions (id, started, metadata) VALUES (?, ?, ?)",
                            (session, datetime.now(timezone.utc).isoformat(), json.dumps(metadata)))

    def finish(self, session: str):
        with self.db:
            self.db.execute("UPDATE sessions SET ended = ? WHERE id = ? AND ended IS NULL",
                            (datetime.now(timezone.utc).isoformat(), session))

    def add(self, events: tuple[AnalysisEvent, ...]):
        with self.db:
            self._insert_records(events)

    def _insert_records(self, events):
        self.db.executemany(
            "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ((e.session_id, e.session_index, timestamp_key(e.timestamp_us), e.sender, e.receiver,
              e.sop, e.message_name, e.crc, event_state(e), e.event_type,
              " ".join(d.code for d in e.diagnostics), e.record.raw_payload,
              getattr(e.record, "cycle_time_ns", None), e.provenance) for e in events),
        )

    def add_sample(self, session, sample):
        data = asdict(sample)
        data.pop("received_monotonic_ns")
        data["received_at"] = sample.received_at.isoformat()
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO samples VALUES (?, ?, ?, ?, ?, ?)", self._sample_row(session, data))

    @staticmethod
    def _sample_row(session, data):
        return (session, timestamp_key(data["timestamp_us"]), data["received_at"],
                data["voltage"], data["current"], json.dumps(data))

    def restore_session(self, session, started, ended, metadata, events, samples, annotations):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.db.execute("SELECT 1 FROM sessions WHERE id = ?", (session,)).fetchone():
                raise ValueError("历史库已存在相同会话")
            self.db.execute("INSERT INTO sessions (id, started, ended, metadata) VALUES (?, ?, ?, ?)",
                            (session, started, ended, json.dumps(metadata)))
            self._insert_records(events)
            self.db.executemany("INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?)",
                                (self._sample_row(session, data) for data in samples))
            self.db.executemany("INSERT INTO annotations VALUES (?, ?, ?, ?)",
                                ((session, frame, value.flagged, value.note) for frame, value in annotations))

    def sessions(self, before: str = "", limit: int = 100):
        sql = "SELECT id, started, metadata FROM sessions"
        if before:
            sql += " WHERE started < ?"
        return [dict(row) for row in self.db.execute(sql + " ORDER BY started DESC LIMIT ?",
                                                     (before, limit) if before else (limit,))]

    def query(self, session: str, *, after=0, limit=200, start=None, end=None, text="", **filters):
        criteria = ["r.session = ?", "r.frame > ?"]
        params = [session, after]
        for operator, value in ((">=", start), ("<=", end)):
            if value is not None:
                criteria.append(f"r.timestamp {operator} ?")
                params.append(timestamp_key(value))
        for field in ("sender", "receiver", "sop", "crc", "state", "event_type"):
            if filters.get(field):
                criteria.append(f"r.{field} = ?")
                params.append(filters[field])
        if text:
            criteria.append("instr(lower(r.message || ' ' || r.diagnostics || ' ' || coalesce(a.note, '')), lower(?)) > 0")
            params.append(text)
        if filters.get("flagged"):
            criteria.append("a.flagged = 1")
        params.append(limit)
        sql = """
            SELECT r.frame, r.timestamp, r.sender, r.receiver, r.sop, r.message, r.crc, r.state,
                   r.event_type, r.diagnostics, a.flagged, a.note
            FROM records r LEFT JOIN annotations a ON r.session = a.session AND r.frame = a.frame
        """
        return [dict(row) for row in self.db.execute(
            sql + " WHERE " + " AND ".join(criteria) + " ORDER BY r.frame LIMIT ?", params
        )]

    def samples(self, session: str, start: int, end: int, limit: int = 4000):
        rows = self.db.execute(
            "SELECT timestamp, voltage, current FROM samples WHERE session = ? AND timestamp BETWEEN ? AND ? "
            "ORDER BY timestamp DESC LIMIT ?", (session, timestamp_key(start), timestamp_key(end), limit)
        ).fetchall()
        return [(int(row["timestamp"]), row["voltage"], row["current"]) for row in reversed(rows)]

    def sample_bounds(self, session: str):
        first = self.db.execute("SELECT timestamp FROM samples WHERE session = ? ORDER BY timestamp LIMIT 1",
                                (session,)).fetchone()
        if first is None:
            return None
        last = self.db.execute("SELECT timestamp FROM samples WHERE session = ? ORDER BY timestamp DESC LIMIT 1",
                               (session,)).fetchone()
        return int(first[0]), int(last[0])

    def annotation(self, session: str, frame: int) -> Annotation:
        row = self.db.execute("SELECT flagged, note FROM annotations WHERE session = ? AND frame = ?",
                              (session, frame)).fetchone()
        return Annotation(bool(row["flagged"]), row["note"]) if row else Annotation()

    def annotate(self, session: str, frame: int, value: Annotation):
        with self.db:
            if value.flagged or value.note:
                self.db.execute("INSERT OR REPLACE INTO annotations VALUES (?, ?, ?, ?)",
                                (session, frame, value.flagged, value.note))
            else:
                self.db.execute("DELETE FROM annotations WHERE session = ? AND frame = ?", (session, frame))

    def annotations(self, session: str, start: int, end: int) -> dict:
        rows = self.db.execute(
            "SELECT frame, flagged, note FROM annotations WHERE session = ? AND frame BETWEEN ? AND ?",
            (session, start, end),
        )
        return {row["frame"]: Annotation(bool(row["flagged"]), row["note"]) for row in rows}

    def remove(self, session: str):
        with self.db:
            self.db.execute("DELETE FROM sessions WHERE id = ?", (session,))
            self.db.execute("DELETE FROM annotations WHERE session = ?", (session,))

    def size_bytes(self):
        stats = self.storage()
        return stats["database"] + stats["wal"]

    def storage(self):
        wal = Path(f"{self.path}-wal")
        try:
            wal_size = wal.stat().st_size
        except FileNotFoundError:
            wal_size = 0
        return {"database": self.path.stat().st_size, "wal": wal_size, "free": disk_usage(self.path.parent).free}

    def session(self, session: str):
        row = self.db.execute("SELECT started, ended, metadata FROM sessions WHERE id = ?", (session,)).fetchone()
        if row is None:
            raise ValueError("历史会话不可用")
        return row["started"], row["ended"], json.loads(row["metadata"])

    def session_samples(self, session: str):
        for row in self.db.execute("SELECT sample FROM samples WHERE session = ? ORDER BY timestamp", (session,)):
            yield json.loads(row["sample"])

    def export_raw(self, session: str, path: Path, cancelled=lambda: False):
        with self.db:
            self.db.execute("BEGIN")
            _, _, metadata = self.session(session)
            with atomic_output(path) as file:
                self.write_raw(session, file, metadata, cancelled)

    def write_raw(self, session, file, metadata, cancelled):
        file.write(_json_line({**metadata, "session_id": session, "format": FORMAT, "version": VERSION}))
        count = 0
        for record in self.db.execute(
            "SELECT frame, payload, cycle, provenance FROM records WHERE session = ? ORDER BY frame", (session,)
        ):
            if cancelled():
                raise InterruptedError("操作已取消")
            count += 1
            if record["frame"] != count:
                raise ValueError("历史会话帧号不连续")
            file.write(_json_line({"payload_hex": record["payload"].hex(), "provenance": record["provenance"],
                                   "cycle_time_ns": record["cycle"]}))
        return count

    @staticmethod
    def _check(database):
        if [row[0] for row in database.execute("PRAGMA integrity_check")] != ["ok"]:
            raise ValueError("SQLite 完整性检查失败")
        if database.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("历史库的外键检查失败")

    def check(self):
        self._check(self.db)

    def backup(self, path: Path, cancelled=lambda: False):
        if self.path.resolve() == path.resolve():
            raise ValueError("请选择与当前历史库不同的文件")
        if any(Path(f"{path}{suffix}").exists() for suffix in ("-wal", "-shm")):
            raise ValueError("备份目标仍有 SQLite 工作文件，请选择另一个目标")
        fd, name = mkstemp(prefix=".history-", suffix=".sqlite3", dir=path.parent)
        os.close(fd)
        temporary = Path(name)
        try:
            target = sqlite3.connect(temporary)
            try:
                self.db.backup(target, pages=256, progress=self._backup_progress(cancelled))
                target.execute("PRAGMA journal_mode = DELETE")
                self._check(target)
            finally:
                target.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _backup_progress(cancelled):
        def progress(*_):
            if cancelled():
                raise InterruptedError("数据库操作已取消")
        return progress

    def restore(self, path: Path, cancelled=lambda: False):
        if self.path.resolve() == path.resolve():
            raise ValueError("请选择备份文件")
        source = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            source.execute("PRAGMA trusted_schema = OFF")
            version = source.execute("PRAGMA user_version").fetchone()[0]
            if version not in (1, 2):
                raise ValueError("历史库备份版本不受支持")
            self._check(source)
            if source.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('view', 'trigger')").fetchone():
                raise ValueError("历史库备份包含无法识别的数据库对象")
            expected = dict(_BASE_COLUMNS)
            if version == 2:
                expected["sessions"] += ("ended",)
                expected["records"] += ("provenance",)
            for table, columns in expected.items():
                actual = tuple(row[1] for row in source.execute(f"PRAGMA table_info({table})"))
                if actual != columns:
                    raise ValueError(f"历史库备份数据表不兼容：{table}")
            suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
            previous = self.path.with_name(f"{self.path.stem}-before-restore-{suffix}.sqlite3")
            self.backup(previous, cancelled)
            source.backup(self.db, pages=256, progress=self._backup_progress(cancelled))
            if version == 1:
                self._upgrade()
            return previous
        finally:
            source.close()
