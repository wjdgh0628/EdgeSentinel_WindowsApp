"""Unit tests for the Week 8 PC dashboard demo (no NPU, camera, or network required)."""

import contextlib
import io
import json
import re
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import yaml

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from ai_engine.replay import run_replay
from scripts import demo

ROOT = Path(__file__).resolve().parents[1]


def _make_video(path: Path, frames: int = 15) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 15.0, (64, 36))
    for _ in range(frames):
        writer.write(np.zeros((36, 64, 3), dtype=np.uint8))
    writer.release()
    return path


def _records(frames: int = 15):
    det = {"class_name": "person", "confidence": 0.9, "bbox": [20.0, 8.0, 32.0, 30.0]}
    return [{"i": i, "t": i / 15.0, "w": 64, "h": 36, "dets": [dict(det)]} for i in range(frames)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = demo.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestDemo(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def test_01_recorded_detector(self):
        recs = _records(2)
        recs[1]["dets"] = [{"class_name": "car", "confidence": 0.8, "bbox": [1.0, 2.0, 3.0, 4.0]}]
        det = demo.RecordedDetector(recs)
        first = det.detect(None)
        self.assertEqual(first[0]["class_name"], "person")
        first[0]["class_name"] = "changed"
        first[0]["bbox"][0] = -1.0
        self.assertEqual(recs[0]["dets"][0]["class_name"], "person")
        self.assertEqual(recs[0]["dets"][0]["bbox"][0], 20.0)
        self.assertEqual(det.detect(None)[0]["class_name"], "car")
        self.assertEqual(det.detect(None), [])
        self.assertEqual(det.last_inference_ms, 0.0)

    def test_02_exit_when_done_removes_work_dir(self):
        video = _make_video(self.dir / "clip.mp4")
        dets = self.dir / "dets.jsonl"
        dets.write_text("\n".join(json.dumps(r) for r in _records()), encoding="utf-8")
        tmp_root = self.dir / "tmp"
        tmp_root.mkdir()
        with patch.object(tempfile, "tempdir", str(tmp_root)), patch.object(
            demo, "run_replay", wraps=run_replay
        ) as replay:
            code, out, err = _run_main(
                ["--video", str(video), "--dets", str(dets), "--port", str(_free_port()), "--exit-when-done"]
            )
        self.assertEqual(code, 0, err)
        work_dir = replay.call_args.args[1]
        self.assertEqual(work_dir.parent, tmp_root.resolve())
        self.assertEqual(list(tmp_root.iterdir()), [])
        self.assertIn("person_detected 1", out)

    @unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
    def test_03_snapshot_served_from_work_dir(self):
        video = _make_video(self.dir / "clip.mp4")
        cfg = yaml.safe_load(demo.DEFAULT_CONFIG.read_text(encoding="utf-8"))
        work = (self.dir / "work").resolve()
        run_replay(video, work, cfg, demo.RecordedDetector(_records()))
        with TestClient(demo.build_app(demo.DEFAULT_CONFIG, work, 8010)) as client:
            items = client.get("/api/events", params={"event_type": "person_detected"}).json()["items"]
            self.assertEqual(len(items), 1)
            resp = client.get(f"/api/events/{items[0]['event_id']}/snapshot")
            services = client.get("/api/status").json()["components"]["services"]
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "image/jpeg")
        self.assertEqual(services, {"status": "unknown"})

    def test_04_missing_video_and_bad_hash(self):
        video = self.dir / "clips" / "vtest.avi"
        argv = ["--video", str(video), "--port", str(_free_port())]
        with patch.object(demo.urllib.request, "urlopen") as urlopen:
            code, _, err = _run_main(argv)
            self.assertEqual(code, 2)
            self.assertIn("--download", err)
            urlopen.assert_not_called()

            urlopen.return_value = io.BytesIO(b"not the clip")
            code, _, err = _run_main(argv + ["--download"])
        self.assertEqual(code, 2)
        self.assertIn("SHA-256", err)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(list(video.parent.iterdir()), [])

    def test_05_port_in_use(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = busy.getsockname()[1]
            code, _, err = _run_main(["--port", str(port)])
        self.assertEqual(code, 2)
        self.assertIn(str(port), err)

    def test_06_dashboard_event_labels(self):
        html = (ROOT / "backend" / "static" / "index.html").read_text(encoding="utf-8")
        table = re.search(r"EVENT_TYPE_LABELS = \{(.*?)\};", html, re.S).group(1)
        for key, label in {
            "person_detected": "사람 감지",
            "vehicle_detected": "차량 감지",
            "object_detected": "물체 감지",
            "sensor_alert": "센서 알림",
            "sensor_alert_cleared": "센서 알림 해제",
        }.items():
            self.assertIn(f'{key}: "{label}"', table)
        self.assertNotIn("innerHTML", html)
        self.assertNotRegex(html, r"https?://(?!127\.0\.0\.1|localhost)")


if __name__ == "__main__":
    unittest.main()
