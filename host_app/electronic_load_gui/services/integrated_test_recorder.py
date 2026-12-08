import json
from itertools import zip_longest
from pathlib import Path
from queue import Empty
from tempfile import TemporaryDirectory
from time import monotonic_ns
from zipfile import ZipFile

from .capture_file import CaptureReader
from .integrated_test_store import IntegratedTestStore, check_cancelled, writer_lock
from .log_service import LogService
from .prototype_session_recorder import QueuedSessionRecorder
from .session_package import RAW, SessionPackage


def verify_capture(path: Path, capture_id: str, protocol_rows, cancelled=lambda: False) -> None:
    """Match the combined timeline's references and bytes against the portable capture."""
    with ZipFile(path) as archive:
        info = archive.getinfo(RAW)
        with CaptureReader.from_native(archive.open(info), info.file_size) as capture:
            if capture.metadata.get("session_id") != capture_id:
                raise ValueError("DRPD 子会话 ID 不一致")
            for entry, row in zip_longest(capture, protocol_rows):
                check_cancelled(cancelled)
                if entry is None or entry.record is None or row is None:
                    raise ValueError("DRPD 原始帧和综合时间轴条数不一致")
                payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
                reference = (payload.get("drpd_session_id"), payload.get("drpd_frame"), payload.get("raw_hex"))
                if reference != (entry.session_id, entry.session_index, entry.record.raw_payload.hex()):
                    raise ValueError(f"DRPD 第 {entry.session_index} 帧与综合时间轴不一致")


class IntegratedTestRecorder(QueuedSessionRecorder):
    """Commit bounded batches and atomically link the finished DRPD capture."""

    def __init__(self, path: Path, metadata: dict, pd_history: Path, *, capacity=4096) -> None:
        super().__init__(capacity)
        self.path = path
        self.metadata = metadata
        self.pd_history = pd_history
        self.capture_id = ""
        self.peak_commit_latency_ns = 0

    def _run(self) -> None:
        lock = None
        locked = False
        try:
            lock = writer_lock(self.path)
            locked = lock.tryLock(0)
            if not locked:
                raise ValueError("综合会话库正在写入")
            with IntegratedTestStore(self.path) as store:
                store.recover_interrupted()
                self._record(store)
        except Exception as exc:
            self._fail_pending(f"综合会话写入失败，{exc}")
        finally:
            if locked:
                lock.unlock()
            self.done.set()

    def _record(self, store: IntegratedTestStore) -> None:
        identifier = self.metadata["session_id"]
        store.create(self.metadata)
        self.ready.set()
        try:
            for first in self._events():
                batch = [first]
                for _ in range(127):
                    try:
                        batch.append(self._queue.get_nowait())
                    except Empty:
                        break
                with store.db:
                    store.append(store.recording_row(event, self.metadata["started_monotonic_ns"]) for event in batch)
                    for event in batch:
                        if event.event_type == "capture_started":
                            store.db.execute("UPDATE sessions SET status = 'RECORDING', capture_id = ? WHERE id = ?",
                                             (event.payload["drpd_session_id"], identifier))
                        elif event.event_type == "stop_requested":
                            store.db.execute("UPDATE sessions SET status = 'DRAINING' WHERE id = ?", (identifier,))
                oldest_received = min(event.timestamp_monotonic_ns for event in batch)
                self.peak_commit_latency_ns = max(self.peak_commit_latency_ns, monotonic_ns() - oldest_received)
                self._committed(len(batch), batch[-1].sequence)
            if not self.progress.reason:
                self._finalize(store, identifier)
                return
        except Exception as exc:
            self._fail_pending(f"会话记录或归档失败，{exc}")
        with store.db:
            store.finish(identifier, self.progress, self.capture_id, self.progress.reason)

    def _finalize(self, store: IntegratedTestStore, identifier: str) -> None:
        progress = self.progress
        if not self.capture_id or progress.received != progress.written or progress.pending:
            raise ValueError("缺少排空证据或写入条数不一致")
        with TemporaryDirectory(dir=self.path.parent, prefix="itest-capture-") as folder:
            artifact = Path(folder) / "capture.drpd-session"
            with LogService(self.pd_history) as history:
                _, ended, _ = history.session(self.capture_id)
                if not ended:
                    raise ValueError("DRPD 子会话尚未结束")
                SessionPackage().export(history, self.capture_id, artifact)
            verify_capture(artifact, self.capture_id, store.events(identifier, "protocol_event"))
            with store.db:
                store.put_capture(identifier, artifact)
                store.finish(identifier, progress, self.capture_id, "")
