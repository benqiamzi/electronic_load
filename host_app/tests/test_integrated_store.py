from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from electronic_load_gui.services.integrated_test_recorder import IntegratedTestRecorder
from electronic_load_gui.services.integrated_test_store import IntegratedTestStore, writer_lock
from electronic_load_gui.services.prototype_test_event import PrototypeTestEvent


class IntegratedTestStoreTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory(dir=Path.cwd()))
        self.db = Path(directory) / "integrated.sqlite3"
        self.identifier = "1" * 32
        self.metadata = {"session_id": self.identifier, "name": "恢复回归", "started_at": "2026-12-04T00:00:00+00:00",
                         "started_monotonic_ns": 100}

    def event(self, sequence):
        return PrototypeTestEvent(self.identifier, sequence, "system", "device_status", self.metadata["started_at"],
                                  100 + sequence, None, {})

    def test_recovery_keeps_committed_prefix_and_respects_active_writer(self):
        with IntegratedTestStore(self.db) as store:
            store.create(self.metadata)
            with store.db:
                store.append([store.recording_row(self.event(1), 100)])
            lock = writer_lock(self.db)
            self.assertTrue(lock.tryLock(0))
            try:
                store.recover_if_idle()
                self.assertEqual(store.session(self.identifier)["status"], "PREPARING")
            finally:
                lock.unlock()
        with IntegratedTestStore(self.db) as reopened:
            reopened.recover_if_idle()
            row = reopened.session(self.identifier)
            self.assertEqual((row["status"], row["written"], row["last_sequence"]), ("FAILED", 1, 1))
            self.assertIsNone(row["dropped"])
            self.assertEqual(len(list(reopened.events(self.identifier))), 1)

    def test_sqlite_failure_preserves_previous_batch_and_reports_lost_records(self):
        recorder = IntegratedTestRecorder(self.db, self.metadata, self.db.with_name("drpd.sqlite3"))
        recorder.submit(self.event(1))
        original = IntegratedTestStore.append

        def write(store, rows):
            rows = tuple(rows)
            if rows[0][1] == 2:
                raise OSError("simulated disk failure")
            original(store, rows)

        with patch.object(IntegratedTestStore, "append", write):
            recorder.start()
            try:
                limit = monotonic() + 3
                while recorder.progress.written < 1 and monotonic() < limit:
                    sleep(0.01)
                self.assertEqual(recorder.progress.written, 1)
                self.assertTrue(recorder.submit(self.event(2)))
                self.assertTrue(recorder.done.wait(3))
            finally:
                recorder.stop("test finished")
                recorder.done.wait(3)
        with IntegratedTestStore(self.db) as store:
            row = store.session(self.identifier)
            self.assertEqual((row["status"], row["received"], row["written"], row["dropped"]), ("FAILED", 2, 1, 1))
            self.assertIn("simulated disk failure", row["reason"])
            self.assertEqual([event["sequence"] for event in store.events(self.identifier)], [1])
