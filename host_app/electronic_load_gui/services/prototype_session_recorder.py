import csv
from contextlib import ExitStack
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from hashlib import file_digest
from io import StringIO
import json
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread

from .capture_file import atomic_output
from .prototype_test_event import PrototypeTestEvent


LOAD_CSV = "load_measurements.csv"
DRPD_CSV = "drpd_telemetry.csv"
PD_JSONL = "pd_events.jsonl"
SYSTEM_JSONL = "system_events.jsonl"
DATA_FILES = (LOAD_CSV, DRPD_CSV, PD_JSONL, SYSTEM_JSONL)
COMMON_FIELDS = tuple(field.name for field in fields(PrototypeTestEvent) if field.name != "payload")
CSV_FIELDS = {
    LOAD_CSV: ("voltage_v", "current_a", "power_w", "left_temperature_c", "right_temperature_c"),
    DRPD_CSV: ("voltage", "current", "dut_cc1", "dut_cc2", "usds_cc1", "usds_cc2", "adc_reference",
               "ground_reference", "current_reference", "elapsed_us", "charge_mah", "energy_mwh"),
}
EVENT_FILES = {"measurement": LOAD_CSV, "analog_sample": DRPD_CSV, "protocol_event": PD_JSONL}


@dataclass(frozen=True, slots=True)
class RecorderProgress:
    received: int = 0
    written: int = 0
    dropped: int = 0
    pending: int = 0
    peak_pending: int = 0
    last_written_sequence: int | None = None
    reason: str = ""


def _json_bytes(data) -> bytes:
    return (json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def _csv_bytes(values) -> bytes:
    output = StringIO(newline="")
    csv.writer(output).writerow(values)
    return output.getvalue().encode("utf-8")


def _write(file, data: bytes) -> None:
    if file.write(data) != len(data):
        raise OSError("记录文件未完整写入")


class QueuedSessionRecorder:
    """Bounded submission and committed-record counters for a background session writer."""

    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("写入队列容量必须为正数")
        self.capacity = capacity
        self.ready = Event()
        self.done = Event()
        self._queue: Queue[PrototypeTestEvent] = Queue(maxsize=capacity)
        self._lock = Lock()
        self._stopping = Event()
        self._received = self._written = self._dropped = self._pending = self._peak_pending = 0
        self._last_written_sequence = None
        self._reason = ""
        self._thread = Thread(target=self._run, name="integrated-session-writer")

    @property
    def progress(self) -> RecorderProgress:
        with self._lock:
            return RecorderProgress(self._received, self._written, self._dropped, self._pending,
                                    self._peak_pending, self._last_written_sequence, self._reason)

    def start(self) -> None:
        try:
            self._thread.start()
        except RuntimeError as exc:
            self._fail_pending(f"无法启动记录线程，{exc}")
            self.done.set()

    def submit(self, event: PrototypeTestEvent) -> bool:
        with self._lock:
            if self._stopping.is_set():
                return False
            self._received += 1
            try:
                self._queue.put_nowait(event)
            except Full:
                self._dropped += 1
                self._reason = f"写入队列已满（容量 {self.capacity}）"
                self._stopping.set()
                return False
            self._pending += 1
            self._peak_pending = max(self._peak_pending, self._pending)
            return True

    def stop(self, reason: str = "") -> None:
        with self._lock:
            if reason and reason not in self._reason:
                self._reason = "；".join(filter(None, (self._reason, reason)))
            self._stopping.set()

    def _fail_pending(self, reason: str) -> None:
        self.stop(reason)
        with self._lock:
            self._dropped += self._pending
            self._pending = 0
        while True:
            try:
                self._queue.get_nowait()
            except Empty:
                break

    def _events(self):
        while not (self._stopping.is_set() and self._queue.empty()):
            try:
                yield self._queue.get(timeout=0.05)
            except Empty:
                continue

    def _committed(self, count: int, sequence: int) -> None:
        with self._lock:
            self._written += count
            self._pending -= count
            self._last_written_sequence = sequence


class PrototypeSessionRecorder(QueuedSessionRecorder):
    """Write the original prototype directory format."""

    def __init__(self, root: Path, metadata: dict, *, capacity: int = 4096) -> None:
        super().__init__(capacity)
        session_id = metadata["session_id"]
        timestamp = datetime.fromisoformat(metadata["started_at"]).strftime("%Y%m%d_%H%M%S")
        self.path = root / f"TEST_{timestamp}_{session_id}"
        self.manifest: dict | None = None
        self._metadata = metadata.copy()
        self._counts = dict.fromkeys(DATA_FILES, 0)

    def _write_event(self, files, event: PrototypeTestEvent) -> None:
        name = EVENT_FILES.get(event.event_type, SYSTEM_JSONL)
        if name in CSV_FIELDS:
            values = [getattr(event, key) for key in COMMON_FIELDS]
            values.extend(event.payload[key] for key in CSV_FIELDS[name])
            data = _csv_bytes(values)
        else:
            data = _json_bytes(asdict(event))
        _write(files[name], data)
        self._counts[name] += 1
        self._committed(1, event.sequence)

    def _run(self) -> None:
        created = False
        try:
            self.path.mkdir(parents=True)
            created = True
            self._write_json("metadata.json", {**self._metadata, "status": "PREPARING"})
            with ExitStack() as stack:
                files = {name: stack.enter_context((self.path / name).open("wb", buffering=0)) for name in DATA_FILES}
                for name, columns in CSV_FIELDS.items():
                    _write(files[name], _csv_bytes((*COMMON_FIELDS, *columns)))
                self.ready.set()
                for event in self._events():
                    self._write_event(files, event)
        except Exception as exc:
            self._fail_pending(f"记录写入失败，{type(exc).__name__}: {exc}")
        finally:
            try:
                if created:
                    self._finalize()
            except Exception as exc:
                self.stop(f"无法写入会话清单，{type(exc).__name__}: {exc}")
            finally:
                self.done.set()

    def _write_json(self, name: str, data: dict) -> None:
        with atomic_output(self.path / name) as output:
            output.write(_json_bytes(data))

    def _finalize(self) -> None:
        ended = datetime.now(timezone.utc).isoformat()
        progress = self.progress
        if progress.received != progress.written or progress.pending:
            if not progress.reason:
                self.stop("记录数量不一致")
        try:
            self._write_json("metadata.json", {**self._metadata, "ended_at": ended, **self._summary()})
        except OSError as exc:
            self.stop(f"更新元数据失败，{exc}")
        try:
            log = {"started_at": self._metadata["started_at"], "ended_at": ended, **self._summary()}
            (self.path / "recorder.log").write_bytes(_json_bytes(log))
        except OSError as exc:
            self.stop(f"写入记录日志失败，{exc}")
        files = {}
        for name in (*DATA_FILES, "metadata.json", "recorder.log"):
            path = self.path / name
            try:
                with path.open("rb") as source:
                    files[name] = {"size_bytes": path.stat().st_size, "sha256": file_digest(source, "sha256").hexdigest()}
                if name in self._counts:
                    files[name]["records"] = self._counts[name]
            except OSError as exc:
                self.stop(f"无法校验 {name}，{exc}")
        manifest = {"format_version": 1, "session_id": self._metadata["session_id"],
                    "started_at": self._metadata["started_at"], "ended_at": ended,
                    **self._summary(), "files": files}
        self._write_json("manifest.json", manifest)
        self.manifest = manifest

    def _summary(self) -> dict:
        progress = self.progress
        return {"status": "FAILED" if progress.reason else "FINALIZED", **asdict(progress)}
