import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager
from event_manager.snapshot_manager import SnapshotManager


def det(conf):
    return {"class_name": "person", "confidence": conf, "bbox": [0, 0, 10, 10]}


class TestEventManager(unittest.TestCase):
    def test_threshold_and_uuid(self):
        m = EventManager("cam-01", EventFilter(), min_confidence=0.5)
        self.assertEqual(m.process([det(0.49)], 10.0), [])
        (event,) = m.process([det(0.5)], 10.0)
        self.assertEqual(uuid.UUID(event.event_id).version, 4)

    def test_snapshot_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = SnapshotManager(tmp)
            frame = np.zeros((32, 32, 3), np.uint8)
            rel = s.save(frame, "abc", "2026-12-18T10:00:00+09:00")
            self.assertEqual(rel, "data/events/2026/12/18/abc.jpg")
            self.assertIsNone(s.save(np.array([]), "bad", "2026-12-18T10:00:00+09:00"))
            self.assertEqual((s.saved_count, s.failed_count), (1, 1))


if __name__ == "__main__":
    unittest.main()
