import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from database.db import SCHEMA, connect, init_db
from database.event_repository import EventRepository
from database.models import Event


def make_event(event_id: str, captured_at: str, snapshot_path: str = None, source: str = "camera") -> Event:
    return Event(
        event_id=event_id,
        event_type="person_detected",
        class_name="person",
        confidence=0.9,
        bbox=[10, 20, 100, 200],
        camera_id="cam-01",
        captured_at=captured_at,
        inference_ms=58.0,
        snapshot_path=snapshot_path,
        source=source,
    )


class TestWeek4Day1Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db_path = self.root / "edgesentinel.db"

    def test_migrate_from_week3_schema_is_idempotent_and_preserves_rows(self):
        # Create Week 3 schema (without uplink_forwarded_at, source, or sensor_readings)
        conn = sqlite3.connect(str(self.db_path))
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, captured_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("legacy-1", "person_detected", "person", 0.88, json.dumps([1, 2, 3, 4]), "cam-01", "2026-12-17T10:00:00+09:00"),
        )
        conn.commit()
        conn.close()

        # Run init_db twice — must be safe and idempotent
        init_db(self.db_path)
        init_db(self.db_path)

        with connect(self.db_path) as conn:
            row = conn.execute("SELECT event_id, source, uplink_forwarded_at FROM events WHERE event_id='legacy-1'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["source"], "camera")
            self.assertIsNone(row["uplink_forwarded_at"])
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sensor_readings'"
            ).fetchone()
            self.assertIsNotNone(tbl)

    def test_pending_uplink_ordered_by_captured_at_asc(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e-late", "2026-12-17T10:00:03+09:00"))
        repo.save(make_event("e-early", "2026-12-17T10:00:01+09:00"))
        repo.save(make_event("e-mid", "2026-12-17T10:00:02+09:00"))

        pending = repo.pending_uplink(limit=10)
        self.assertEqual([e.event_id for e in pending], ["e-early", "e-mid", "e-late"])

    def test_mark_uplinked_once_and_removes_from_pending(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))
        self.assertTrue(repo.mark_uplinked("e1"))
        self.assertFalse(repo.mark_uplinked("e1"))
        self.assertEqual(repo.pending_uplink(), [])

    def test_uplink_stats_backlog_and_kst_iso(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))
        repo.save(make_event("e2", "2026-12-17T10:00:02+09:00"))

        s1 = repo.uplink_stats()
        self.assertEqual(s1["uplink_backlog"], 2)
        self.assertIsNone(s1["last_uplinked_at"])

        repo.mark_uplinked("e1")
        s2 = repo.uplink_stats()
        self.assertEqual(s2["uplink_backlog"], 1)
        self.assertIsNotNone(s2["last_uplinked_at"])
        self.assertIn("+09:00", s2["last_uplinked_at"])

    def test_clear_snapshots_keeps_pending_uplink_event_row(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e-snap", "2026-12-17T10:00:01+09:00", snapshot_path="data/events/2026/12/17/e-snap.jpg"))
        self.assertTrue(repo.clear_snapshots(["data/events/2026/12/17/e-snap.jpg"]))

        ev = repo.get("e-snap")
        self.assertIsNotNone(ev)
        self.assertIsNone(ev.snapshot_path)
        self.assertEqual([e.event_id for e in repo.pending_uplink()], ["e-snap"])

    def test_event_to_payload_includes_source(self):
        ev = make_event("e-src", "2026-12-17T10:00:01+09:00", source="camera")
        payload = ev.to_payload("orangepi-01")
        self.assertEqual(payload["source"], "camera")
        self.assertEqual(payload["device_id"], "orangepi-01")
        self.assertEqual(payload["schema_version"], 1)


if __name__ == "__main__":
    unittest.main()
