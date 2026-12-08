from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from check_prototype_session import check_session
from electronic_load_gui.services.prototype_session_recorder import LOAD_CSV, PrototypeSessionRecorder
from electronic_load_gui.services.prototype_test_event import PrototypeTestEvent


class PrototypeSessionRecorderTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(dir=Path.cwd()))
        self.root = Path(directory)
        self.metadata = {"session_id": "unit-test", "started_at": "2026-12-04T00:00:00+00:00",
                         "started_monotonic_ns": 100}

    def event(self, sequence, kind="device_status", payload=None):
        return PrototypeTestEvent("unit-test", sequence, "system", kind, self.metadata["started_at"],
                                  100 + sequence, None, payload or {})

    def test_event_and_complete_manifest(self):
        recorder = PrototypeSessionRecorder(self.root, self.metadata)
        started = self.event(1, "session_started")
        self.assertEqual(asdict(started)["timestamp_monotonic_ns"], 101)
        self.assertIsNone(started.device_timestamp_us)
        self.assertTrue(recorder.submit(started))
        self.assertTrue(recorder.submit(self.event(2, "measurement", {
            "voltage_v": 5, "current_a": 1.25, "power_w": 6.25,
            "left_temperature_c": 23, "right_temperature_c": 24,
        })))
        self.assertTrue(recorder.submit(self.event(3, "session_stopped", {
            "drpd_capture_drained": True, "drpd_device_queue": 0, "drpd_pending": 0,
        })))
        recorder.start()
        recorder.stop()
        self.assertTrue(recorder.done.wait(3))
        result = check_session(recorder.path)
        self.assertEqual(result["record_counts"][LOAD_CSV], 1)
        self.assertEqual((result["written"], result["sha256_files_verified"]), (3, 6))
        self.assertTrue(recorder.ready.is_set())
        self.assertEqual(recorder.manifest["files"][LOAD_CSV]["sha256"],
                         sha256((recorder.path / LOAD_CSV).read_bytes()).hexdigest())
        data = recorder.path / LOAD_CSV
        original = data.read_bytes()
        data.write_bytes(original.replace(b"1.25", b"1.26"))
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            check_session(recorder.path)

    def test_queue_overflow_keeps_admitted_events_and_marks_failed(self):
        recorder = PrototypeSessionRecorder(self.root, self.metadata, capacity=1)
        self.assertTrue(recorder.submit(self.event(1)))
        self.assertFalse(recorder.submit(self.event(2)))
        recorder.start()
        self.assertTrue(recorder.done.wait(3))
        manifest = recorder.manifest
        self.assertEqual(manifest["status"], "FAILED")
        self.assertIn("队列已满", manifest["reason"])
        self.assertEqual((manifest["received"], manifest["written"], manifest["dropped"], manifest["pending"]), (2, 1, 1, 0))
        self.assertEqual(manifest["last_written_sequence"], 1)

    def test_write_error_keeps_existing_files_and_diagnoses_pending_loss(self):
        recorder = PrototypeSessionRecorder(self.root, self.metadata)
        self.assertTrue(recorder.submit(self.event(1)))
        self.assertTrue(recorder.submit(self.event(2)))
        write_event = recorder._write_event

        def fail_second(files, event):
            if event.sequence == 2:
                raise OSError("disk full")
            write_event(files, event)

        with patch.object(recorder, "_write_event", side_effect=fail_second):
            recorder.start()
            self.assertTrue(recorder.done.wait(3))
        manifest = recorder.manifest
        self.assertEqual(manifest["status"], "FAILED")
        self.assertIn("disk full", manifest["reason"])
        self.assertEqual((manifest["written"], manifest["dropped"], manifest["last_written_sequence"]), (1, 1, 1))
        self.assertEqual(json.loads((recorder.path / "system_events.jsonl").read_text())["sequence"], 1)

    def test_stop_does_not_block_submitter_while_writer_is_busy(self):
        recorder = PrototypeSessionRecorder(self.root, self.metadata)
        release = Event()
        in_write = Event()
        write_event = recorder._write_event

        def slow_write(files, record):
            in_write.set()
            if not release.wait(3):
                raise TimeoutError("test writer did not resume")
            write_event(files, record)

        self.assertTrue(recorder.submit(self.event(1)))
        with patch.object(recorder, "_write_event", side_effect=slow_write):
            recorder.start()
            try:
                self.assertTrue(in_write.wait(3))
                self.assertTrue(recorder.submit(self.event(2)))
                recorder.stop("user cancelled")
                self.assertFalse(recorder.done.is_set())
                self.assertFalse(recorder.submit(self.event(3)))
            finally:
                release.set()
                self.assertTrue(recorder.done.wait(3))
        self.assertEqual((recorder.progress.written, recorder.progress.pending), (2, 0))
        self.assertEqual(recorder.manifest["reason"], "user cancelled")
