import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import QLockFile


SAMPLE_KINDS = ("measurement", "analog_sample")
ACTIVE_STATES = ("PREPARING", "RECORDING", "DRAINING")
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
    duration_ns INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, metadata TEXT NOT NULL,
    capture_id TEXT, received INTEGER NOT NULL DEFAULT 0, written INTEGER NOT NULL DEFAULT 0,
    dropped INTEGER, last_sequence INTEGER, reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL, offset_ns INTEGER NOT NULL CHECK(offset_ns >= 0),
    timestamp_utc TEXT NOT NULL, device_timestamp_us TEXT, source TEXT NOT NULL,
    event_type TEXT NOT NULL, payload TEXT NOT NULL,
    PRIMARY KEY(session_id, sequence)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS events_by_time ON events(session_id, offset_ns, sequence);
CREATE INDEX IF NOT EXISTS events_by_kind ON events(session_id, event_type, offset_ns, sequence);
CREATE TABLE IF NOT EXISTS captures (
    session_id TEXT NOT NULL UNIQUE REFERENCES sessions(id) ON DELETE CASCADE,
    digest TEXT NOT NULL, package BLOB NOT NULL
);
PRAGMA user_version = 1;
"""

AUTOMATION_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS automation_runs (
    id TEXT PRIMARY KEY, session_id TEXT, started_at TEXT NOT NULL, ended_at TEXT,
    status TEXT NOT NULL, metadata TEXT NOT NULL, result TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS automation_events (
    run_id TEXT NOT NULL REFERENCES automation_runs(id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL, offset_ns INTEGER NOT NULL, timestamp_utc TEXT NOT NULL,
    kind TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id, sequence)
) WITHOUT ROWID;
PRAGMA user_version = 2;
COMMIT;
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def check_cancelled(cancelled) -> None:
    if cancelled():
        raise InterruptedError("操作已取消")


def writer_lock(path: Path) -> QLockFile:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + ".writer.lock")
    lock.setStaleLockTime(0)
    return lock


class IntegratedTestStore:
    """Own a thread-local connection to the integrated session database."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self.db.execute("PRAGMA journal_mode = WAL")
                self.db.executescript(SCHEMA)
            if version in (0, 1):
                self.db.executescript(AUTOMATION_SCHEMA)
            elif version != 2:
                raise ValueError(f"综合会话数据库版本不受支持（{version}）")
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def recover_if_idle(self) -> None:
        lock = writer_lock(self.path)
        if lock.tryLock(0):
            try:
                self.recover_interrupted()
            finally:
                lock.unlock()

    def recover_interrupted(self) -> None:
        # Only call while holding the writer lock. Already committed batches survive.
        with self.db:
            self.db.execute("""
                UPDATE sessions SET status = 'FAILED', ended_at = ?,
                    reason = '应用上次退出时会话尚未完成，未提交的条数未知',
                    received = (SELECT COUNT(*) FROM events WHERE session_id = sessions.id),
                    written = (SELECT COUNT(*) FROM events WHERE session_id = sessions.id),
                    last_sequence = (SELECT MAX(sequence) FROM events WHERE session_id = sessions.id),
                    duration_ns = COALESCE((SELECT MAX(offset_ns) FROM events WHERE session_id = sessions.id), 0)
                WHERE status IN (?, ?, ?)
                """, (utc_now(), *ACTIVE_STATES))

    @staticmethod
    def _header(row) -> dict:
        return {**dict(row), "metadata": json.loads(row["metadata"])}

    def sessions(self, limit=100) -> list[dict]:
        return [self._header(row) for row in self.db.execute(
            "SELECT * FROM sessions ORDER BY started_at DESC, id DESC LIMIT ?", (limit,))]

    def session(self, session_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return self._header(row) if row is not None else None

    def create(self, metadata: dict) -> None:
        portable = {key: value for key, value in metadata.items() if key != "started_monotonic_ns"}
        with self.db:
            self.db.execute("INSERT INTO sessions(id,name,started_at,status,metadata) VALUES (?,?,?,?,?)",
                            (metadata["session_id"], metadata["name"], metadata["started_at"],
                             "PREPARING", json_text(portable)))

    def append(self, rows) -> None:
        self.db.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)

    @staticmethod
    def recording_row(event, origin: int) -> tuple:
        device_time = str(event.device_timestamp_us) if event.device_timestamp_us is not None else None
        return (event.session_id, event.sequence, event.timestamp_monotonic_ns - origin, event.timestamp_utc,
                device_time, event.source, event.event_type, json_text(event.payload))

    def events(self, session_id: str, kind=None):
        if kind is None:
            return self.db.execute("SELECT * FROM events WHERE session_id = ? ORDER BY sequence", (session_id,))
        if kind == "timeline":
            return self.db.execute("SELECT * FROM events WHERE session_id = ? AND event_type NOT IN (?, ?) "
                                   "ORDER BY sequence", (session_id, *SAMPLE_KINDS))
        return self.db.execute("SELECT * FROM events WHERE session_id = ? AND event_type = ? ORDER BY sequence",
                               (session_id, kind))

    def view(self, session_id: str, start_ns: int, end_ns: int) -> dict:
        views = {}
        for kind, limit in (("measurement", 4096), ("analog_sample", 2048), ("protocol_event", 240)):
            rows = self.db.execute("SELECT * FROM events WHERE session_id = ? AND event_type = ? "
                                   "AND offset_ns BETWEEN ? AND ? ORDER BY offset_ns DESC, sequence DESC LIMIT ?",
                                   (session_id, kind, start_ns, end_ns, limit)).fetchall()
            views[kind] = [{**dict(row), "payload": json.loads(row["payload"])} for row in reversed(rows)]
        return views

    def finish(self, session_id: str, progress, capture_id: str, reason: str) -> None:
        duration = self.db.execute("SELECT COALESCE(MAX(offset_ns), 0) FROM events WHERE session_id = ?",
                                   (session_id,)).fetchone()[0]
        self.db.execute("""UPDATE sessions SET ended_at = ?, duration_ns = ?, status = ?, capture_id = ?,
                        received = ?, written = ?, dropped = ?, last_sequence = ?, reason = ? WHERE id = ?""",
                        (utc_now(), duration, "FAILED" if reason else "FINALIZED", capture_id or None,
                         progress.received, progress.written, progress.dropped, progress.last_written_sequence,
                         reason, session_id))

    def capture_digest(self, session_id: str) -> str | None:
        row = self.db.execute("SELECT digest FROM captures WHERE session_id = ?", (session_id,)).fetchone()
        return row[0] if row is not None else None

    def put_capture(self, session_id: str, path: Path, cancelled=lambda: False) -> None:
        with path.open("rb") as stream:
            size = path.stat().st_size
            if not 0 < size <= 512 * 1024 * 1024:
                raise ValueError("DRPD 子会话大小超出支持范围")
            rowid = self.db.execute("INSERT INTO captures VALUES (?, '', zeroblob(?))", (session_id, size)).lastrowid
            digest = sha256()
            with closing(self.db.blobopen("captures", "package", rowid)) as target:
                while chunk := stream.read(1024 * 1024):
                    check_cancelled(cancelled)
                    digest.update(chunk)
                    target.write(chunk)
            self.db.execute("UPDATE captures SET digest = ? WHERE rowid = ?", (digest.hexdigest(), rowid))

    def copy_capture(self, session_id: str, output, cancelled=lambda: False) -> None:
        row = self.db.execute("SELECT rowid FROM captures WHERE session_id = ?", (session_id,)).fetchone()
        if row is None:
            raise ValueError("会话缺少已归档的 DRPD 捕获")
        with closing(self.db.blobopen("captures", "package", row[0], readonly=True)) as content:
            while chunk := content.read(1024 * 1024):
                check_cancelled(cancelled)
                output.write(chunk)
