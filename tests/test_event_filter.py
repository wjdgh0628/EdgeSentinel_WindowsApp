import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from event_manager.event_filter import EventFilter

PERSON = {"class_name": "person", "confidence": 0.9, "bbox": [0, 0, 100, 100]}


class TestEventFilter(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.f = EventFilter(cooldown_sec=10, clock=lambda: self.now)

    def test_suppress_while_visible_then_new_after_absence(self):
        self.assertEqual(len(self.f.filter([PERSON])), 1)
        for self.now in (5, 10, 15):
            self.assertEqual(self.f.filter([PERSON]), [])
        self.now = 26
        self.assertEqual(len(self.f.filter([PERSON])), 1)

    def test_second_person_elsewhere_is_new(self):
        self.f.filter([PERSON])
        other = dict(PERSON, bbox=[500, 0, 600, 100])
        self.assertEqual(self.f.filter([PERSON, other]), [other])


if __name__ == "__main__":
    unittest.main()
