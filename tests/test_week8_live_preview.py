"""Live preview: frames are produced faster only while a dashboard is watching."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

from ai_engine.live_preview import VIEWER_MARK_NAME, PreviewSchedule, PreviewWorker, viewer_active
from ai_engine.pipeline import FramePipeline

try:
    from fastapi.testclient import TestClient

    from backend import app as backend_app
    from backend.settings import BackendSettings

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

ROOT = Path(__file__).resolve().parents[1]


class TestSchedule(unittest.TestCase):
    @staticmethod
    def count(schedule, live, start, seconds, fps=15.0):
        return sum(schedule.due(start + i / fps, live) for i in range(int(seconds * fps)))

    def test_01_rate_follows_viewer(self):
        s = PreviewSchedule(idle_interval_sec=2.0, live_fps=10)
        self.assertEqual(self.count(s, False, 100.0, 10), 5)
        self.assertAlmostEqual(self.count(s, True, 110.0, 10), 100, delta=2)
        self.assertLessEqual(self.count(s, False, 120.0, 10), 6)

    def test_02_viewer_gets_a_frame_at_once(self):
        s = PreviewSchedule(idle_interval_sec=60.0, live_fps=10)
        self.assertTrue(s.due(0.0, False))
        self.assertFalse(s.due(1.0, False))
        self.assertTrue(s.due(1.1, True))

    def test_03_live_off_and_no_burst_after_stall(self):
        off = PreviewSchedule(idle_interval_sec=2.0, live_fps=0)
        self.assertEqual(self.count(off, True, 0.0, 10), 5)
        s = PreviewSchedule(idle_interval_sec=2.0, live_fps=10)
        s.due(0.0, True)
        self.assertTrue(s.due(30.0, True))
        self.assertLessEqual(self.count(s, True, 30.01, 1, fps=100.0), 12)

    def test_04_viewer_mark_age(self):
        with tempfile.TemporaryDirectory() as td:
            mark = Path(td) / VIEWER_MARK_NAME
            self.assertFalse(viewer_active(mark))
            mark.touch()
            self.assertTrue(viewer_active(mark))
            for offset in (-6, 60):
                os.utime(mark, (time.time() + offset,) * 2)
                self.assertFalse(viewer_active(mark))


class TestWorker(unittest.TestCase):
    def test_05_busy_worker_drops_and_survives_errors(self):
        gate, started, seen = threading.Event(), threading.Event(), []

        def render(n):
            started.set()
            gate.wait(5)
            seen.append(n)
            if n == 1:
                raise RuntimeError("boom")

        w = PreviewWorker(render)
        self.addCleanup(w.close)
        t0 = time.monotonic()
        self.assertTrue(w.submit(n=1))
        self.assertTrue(started.wait(5))
        self.assertFalse(w.submit(n=2))
        self.assertLess(time.monotonic() - t0, 1.0)  # the caller never waits for rendering
        with self.assertLogs("ai_engine.live_preview", "WARNING"):
            gate.set()
            deadline = time.monotonic() + 5
            while not w.submit(n=3) and time.monotonic() < deadline:
                time.sleep(0.005)
        w.close()
        self.assertEqual(seen, [1, 3])
        self.assertFalse(w.submit(n=4))

    def test_06_overlay_is_a_copy(self):
        cfg = {"events": {"mode": "track"}, "analytics": {"tracker": {"min_hits": 1}}}
        p = FramePipeline(cfg, "c", MagicMock(), MagicMock())
        frame = np.zeros((72, 128, 3), dtype=np.uint8)
        det = {"class_name": "person", "confidence": 0.9, "bbox": [10, 10, 30, 60]}
        p.process(frame, [det], 1.0, 0.0)
        ov = p.preview_overlay()
        before = p.draw_preview(frame, width=128, overlay=ov)
        p.process(frame, [{**det, "bbox": [14, 10, 34, 60]}], 1.0, 0.1)
        self.assertEqual(tuple(ov["tracks"][0]["bbox"]), (10, 10, 30, 60))
        self.assertTrue(np.array_equal(before, p.draw_preview(frame, width=128, overlay=ov)))
        self.assertFalse(np.array_equal(before, p.draw_preview(frame, width=128)))


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.shm = Path(td.name)
        self.mark = self.shm / VIEWER_MARK_NAME
        self.settings = BackendSettings(
            root=self.shm, db_path=self.shm / "x.db", snapshot_dir=Path("s"), shm_dir=self.shm
        )
        self.client = TestClient(backend_app.create_app(self.settings, service_checker=MagicMock()))

    def write(self, data):
        tmp = self.shm / "preview.jpg.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, self.shm / "preview.jpg")

    def get(self, after, client=None, **kw):
        return (client or self.client).get("/api/analytics/preview", params={"after": after}, **kw)

    def test_07_mark_name_matches(self):
        self.assertEqual(backend_app.VIEWER_MARK_NAME, VIEWER_MARK_NAME)

    def test_08_plain_request_does_not_mark_viewer(self):
        self.write(b"one")
        r = self.client.get("/api/analytics/preview")
        self.assertEqual((r.status_code, r.content), (200, b"one"))
        self.assertFalse(self.mark.exists())

    def test_09_live_request_waits_for_new_image(self):
        self.write(b"one")
        first = self.get("0")
        self.assertEqual(first.content, b"one")
        self.assertTrue(self.mark.exists())
        timer = threading.Timer(0.3, self.write, [b"two"])
        timer.start()
        self.addCleanup(timer.join)
        second = self.get(first.headers["x-preview-id"])
        self.assertEqual((second.status_code, second.content), (200, b"two"))
        self.assertNotEqual(first.headers["x-preview-id"], second.headers["x-preview-id"])

    def test_10_no_new_image_gives_204(self):
        self.write(b"one")
        pid = self.get("0").headers["x-preview-id"]
        t0 = time.monotonic()
        r = self.get(pid)
        self.assertGreaterEqual(time.monotonic() - t0, 0.9)
        self.assertEqual((r.status_code, r.content), (204, b""))
        self.assertIn("x-preview-age-sec", r.headers)

    def test_11_missing_image_and_auth(self):
        self.assertEqual(self.get("0").status_code, 404)
        self.mark.unlink()
        self.write(b"one")
        token = "secret-token-123456"
        client = TestClient(
            backend_app.create_app(self.settings, auth_token=token, service_checker=MagicMock())
        )
        self.assertEqual(self.get("0", client).status_code, 401)
        self.assertFalse(self.mark.exists())
        self.assertEqual(self.get("0", client, headers={"Authorization": f"Bearer {token}"}).status_code, 200)
        self.assertTrue(self.mark.exists())


if __name__ == "__main__":
    unittest.main()
