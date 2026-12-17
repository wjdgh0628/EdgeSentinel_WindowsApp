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
from event_manager.publisher import EventPublisher


def make(event_id="e1"):
    return Event(
        event_id,
        "person_detected",
        "person",
        0.9,
        [1, 2, 3, 4],
        "cam-01",
        "2026-12-18T10:00:00.000+09:00",
    )


class TestRepository(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "t.db"
        self.repo = EventRepository(self.path)

    def test_crud_and_persistence(self):
        self.assertTrue(self.repo.save(make()))
        again = EventRepository(self.path)
        self.assertEqual(again.get("e1"), make())
        self.assertEqual(len(again.recent()), 1)
        self.assertEqual(len(again.by_date("2026-12-18")), 1)
        self.assertEqual(again.by_date("2026-12-19"), [])
        self.assertEqual(len(again.by_class("person")), 1)

    def test_save_failure_returns_false(self):
        self.repo.save(make())
        self.assertFalse(self.repo.save(make()))
        self.assertEqual(self.repo.failed_count, 1)

    def test_mqtt_down_keeps_event_then_marks_after_ack(self):
        self.repo.save(make())
        mqtt = MagicMock()
        mqtt.publish_tracked.return_value = None
        pub = EventPublisher(mqtt, self.repo, "t", "dev")
        pub.send(make())
        self.assertEqual(len(self.repo.unpublished()), 1)
        info = MagicMock()
        info.is_published.return_value = True
        mqtt.publish_tracked.return_value = info
        mqtt.is_connected = True
        pub.resend_unpublished()
        pub.poll()
        self.assertEqual(self.repo.unpublished(), [])


if __name__ == "__main__":
    unittest.main()
