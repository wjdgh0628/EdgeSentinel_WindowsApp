import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from database.event_repository import EventRepository
from database.models import Event
from event_manager.spool import EventSpool
from recovery_manager.policy import RestartLimiter
from system_monitor.health import evaluate, new_instance_id, read_heartbeat, write_heartbeat
from system_monitor.retention import cleanup_snapshots

EVENT = Event(
    "e1",
    "person_detected",
    "person",
    0.9,
    [1, 2, 3, 4],
    "cam-01",
    "2026-12-21T10:00:00.000+09:00",
    snapshot_path="data/events/a.jpg",
)


class TestWeek3(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_spool_keeps_event_until_db_recovers(self):
        spool = EventSpool(self.root / "spool")
        spool.add(EVENT)
        broken = MagicMock()
        broken.get.return_value = None
        broken.save.return_value = False
        self.assertEqual(spool.flush(broken), 0)
        repo = EventRepository(self.root / "t.db")
        self.assertEqual(EventSpool(self.root / "spool").flush(repo), 1)
        self.assertEqual(repo.get("e1"), EVENT)
        self.assertEqual(list((self.root / "spool").glob("*.json")), [])

    def test_spool_memory_limit_preserves_oldest(self):
        bad_dir = self.root / "not_a_dir"
        bad_dir.write_text("block")
        spool = EventSpool(bad_dir, max_memory=2)
        e1 = Event("e1", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:00.000+09:00")
        e2 = Event("e2", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:01.000+09:00")
        e3 = Event("e3", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:02.000+09:00")
        self.assertTrue(spool.add(e1))
        self.assertTrue(spool.add(e2))
        self.assertFalse(spool.add(e3))
        self.assertEqual(spool.dropped_count, 1)

    def test_health_states_and_instance_id(self):
        hb_path = self.root / "heartbeat.json"
        iid = new_instance_id()
        write_heartbeat(hb_path, frames=10, last_frame=100.0, instance_id=iid)
        loaded = read_heartbeat(hb_path)
        self.assertEqual(loaded["instance_id"], iid)

        hb = {"loop": 100.0, "frame": 100.0}
        self.assertEqual(evaluate(hb, 110), "ok")
        self.assertEqual(evaluate(hb, 131), "stalled")
        self.assertEqual(evaluate({"loop": 130.0, "frame": 90.0}, 131), "degraded")
        self.assertEqual(evaluate(hb, 50), "unknown")
        self.assertEqual(evaluate(None, 50), "unknown")

    def test_retention_updates_db_before_deleting_files(self):
        (self.root / "data/events").mkdir(parents=True)
        old = self.root / "data/events/a.jpg"
        new = self.root / "data/events/b.jpg"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        os.utime(old, (0, 0))

        broken_repo = MagicMock()
        broken_repo.clear_snapshots.return_value = False
        self.assertEqual(cleanup_snapshots(self.root, "data/events", 7, 100, broken_repo), [])
        self.assertTrue(old.exists())

        repo = EventRepository(self.root / "t.db")
        repo.save(EVENT)
        removed = cleanup_snapshots(self.root, "data/events", 7, 100, repo)
        self.assertEqual(removed, ["data/events/a.jpg"])
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertIsNone(repo.get("e1").snapshot_path)

    def test_restart_limit(self):
        limiter = RestartLimiter(2, 600)
        self.assertEqual([limiter.allow(t) for t in (0, 1, 2, 601)], [True, True, False, True])


if __name__ == "__main__":
    unittest.main()
