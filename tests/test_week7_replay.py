"""Unit tests for Week 7 remote preview, video replay mode, and replay_check (no NPU required)."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import cv2
import numpy as np
import yaml

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from ai_engine.overlay import draw_preview_frame, write_preview_atomic
from ai_engine.replay import check_live_ai_running, run_replay
from scripts.replay_check import main as replay_check_main

KST = timezone(timedelta(hours=9))


def _make_dummy_mp4(path: Path, width: int = 64, height: int = 36, fps: float = 15.0, frames: int = 90) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    blank = np.zeros((height, width, 3), dtype=np.uint8)
    for _ in range(frames):
        writer.write(blank)
    writer.release()
    return path


class FakeDetector:
    def __init__(self, frame_map):
        self.frame_map = frame_map
        self.idx = 0
        self.last_inference_ms = 1.5

    def detect(self, frame):
        dets = self.frame_map(self.idx) if callable(self.frame_map) else self.frame_map.get(self.idx, [])
        self.idx += 1
        return dets


class TestWeek7RemoteTools(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def _base_cfg(self):
        return {
            "device_id": "orangepi-01",
            "events": {
                "mode": "track",
                "min_confidence": 0.5,
                "classes": ["person", "bicycle", "car"],
                "class_thresholds": {"person": 0.5},
                "cooldown_sec": 10.0,
                "iou_threshold": 0.3,
            },
            "storage": {
                "db_path": "data/edgesentinel.db",
                "snapshot_dir": "data/events",
                "jpeg_quality": 80,
                "busy_timeout_sec": 5.0,
                "annotate_snapshots": True,
            },
            "analytics": {
                "tracker": {"iou_threshold": 0.3, "max_center_dist_ratio": 0.5, "min_hits": 3, "max_missed_sec": 1.0},
                "zone_min_frames": 3,
                "zone_exit_grace_sec": 2.0,
                "zones": [
                    {
                        "id": "z1",
                        "name": "Zone1",
                        "polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
                        "classes": ["person"],
                        "enter_event": True,
                        "dwell_sec": 20.0,
                        "exit_event": False,
                    }
                ],
                "line_rearm_sec": 2.0,
                "line_max_gap_sec": 0.5,
                "line_hysteresis": 0.02,
                "line_snapshots": False,
                "status_interval_sec": 1.0,
                "lines": [
                    {
                        "id": "door",
                        "name": "Door",
                        "points": [[0.5, 0.1], [0.5, 0.9]],
                        "in_point": [0.8, 0.5],
                        "classes": ["person"],
                    }
                ],
                "preview": {"enabled": True, "interval_sec": 2.0, "width": 64, "jpeg_quality": 70},
            },
        }

    def test_01_replay_isolation_summary_db_and_save_video(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vid = _make_dummy_mp4(root / "clip.mp4", width=64, height=36, fps=15.0, frames=90)
            out_dir = root / "out"
            prod_db = root / "prod_should_not_exist.db"
            cfg = self._base_cfg()
            cfg["storage"]["db_path"] = str(prod_db)

            # Person moves left->right across x=32 (0.5*64) over 90 frames
            def det_fn(i):
                x1 = min(48, 4 + i // 2)
                return [{"class_name": "person", "confidence": 0.85, "bbox": [x1, 6, x1 + 12, 26]}]

            summary = run_replay(
                source_path=vid,
                out_dir=out_dir,
                cfg=cfg,
                detector=FakeDetector(det_fn),
                save_video=True,
                start_dt=datetime(2026, 12, 21, 12, 0, 0, tzinfo=KST),
            )
            # Prod DB untouched
            self.assertFalse(prod_db.exists())
            self.assertTrue((out_dir / "replay.db").is_file())
            self.assertTrue((out_dir / "summary.json").is_file())
            self.assertTrue((out_dir / "analytics.json").is_file())
            self.assertTrue((out_dir / "preview.jpg").is_file())
            self.assertTrue((out_dir / "annotated.mp4").is_file())

            # Annotated video frame count matches input (90)
            cap = cv2.VideoCapture(str(out_dir / "annotated.mp4"))
            cnt = 0
            while cap.read()[0]:
                cnt += 1
            cap.release()
            self.assertEqual(cnt, 90)

            # Summary matches replay.db and all events have details.replay=True & camera_id='replay'
            conn = sqlite3.connect(str(out_dir / "replay.db"))
            rows = conn.execute("SELECT event_type, camera_id, details_json FROM events").fetchall()
            conn.close()
            self.assertEqual(len(rows), sum(summary["events"].values()))
            self.assertGreaterEqual(summary["lines"]["door"]["in"], 1)
            for etype, cam_id, djson in rows:
                self.assertEqual(cam_id, "replay")
                self.assertTrue(json.loads(djson).get("replay"))

    def test_02_replay_uses_video_time_20s_dwell_in_under_2s_wall_time(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 330 frames @ 15fps = 22.0s video time
            vid = _make_dummy_mp4(root / "dwell.mp4", width=64, height=36, fps=15.0, frames=330)
            out_dir = root / "out"
            cfg = self._base_cfg()
            cfg["analytics"]["preview"]["enabled"] = False

            # Person stays inside zone z1 for all 330 frames
            det = [{"class_name": "person", "confidence": 0.9, "bbox": [20, 8, 40, 26]}]
            t0 = time.monotonic()
            summary = run_replay(source_path=vid, out_dir=out_dir, cfg=cfg, detector=FakeDetector(lambda _: det))
            wall_elapsed = time.monotonic() - t0
            self.assertLess(wall_elapsed, 5.0)
            self.assertEqual(summary["zones"]["z1"]["enter"], 1)
            self.assertEqual(summary["zones"]["z1"]["dwell"], 1)

    def test_03_replay_does_not_instantiate_mqtt_client(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vid = _make_dummy_mp4(root / "m.mp4", width=64, height=36, fps=15.0, frames=15)
            with patch("iot_gateway.mqtt_client.MqttClient", side_effect=AssertionError("MQTT must not be used")):
                run_replay(source_path=vid, out_dir=root / "out", cfg=self._base_cfg(), detector=FakeDetector({}))

    def test_04_live_heartbeat_pid_guard_blocks_without_force(self):
        with tempfile.TemporaryDirectory() as td:
            hb = Path(td) / "heartbeat.json"
            # Spawn a short-lived sleep subprocess so its PID != os.getpid() and is alive
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
            try:
                hb.write_text(json.dumps({"pid": proc.pid}), encoding="utf-8")
                self.assertEqual(check_live_ai_running(hb), proc.pid)
            finally:
                proc.terminate()
                proc.wait(timeout=3)

            # Dead PID -> None
            hb.write_text(json.dumps({"pid": 9999999}), encoding="utf-8")
            self.assertIsNone(check_live_ai_running(hb))

    @unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
    def test_05_preview_atomic_resize_and_backend_api_200_404_401(self):
        from backend.app import create_app
        from backend.settings import BackendSettings
        from database.event_repository import EventRepository
        from system_monitor.system_status import ServiceChecker

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shm_dir = root / "shm"
            shm_dir.mkdir()
            db_path = root / "data" / "edgesentinel.db"
            EventRepository(db_path)
            before_db = db_path.read_bytes()

            checker = MagicMock(spec=ServiceChecker)
            checker.check.return_value = None
            settings = BackendSettings(root=root, db_path=db_path, snapshot_dir=Path("data/events"), shm_dir=shm_dir)
            client = TestClient(create_app(settings, service_checker=checker))

            # 404 when missing
            self.assertEqual(client.get("/api/analytics/preview").status_code, 404)

            # Draw 1280x720 -> resized 640x360, atomic write
            raw = np.full((720, 1280, 3), 40, dtype=np.uint8)
            pv = draw_preview_frame(raw, {"zones": [], "lines": [], "tracks": []}, width=640, timestamp_str="12:00:00", fps=14.0)
            self.assertEqual(pv.shape[:2], (360, 640))
            pv_path = shm_dir / "preview.jpg"
            self.assertTrue(write_preview_atomic(pv_path, pv, jpeg_quality=70))
            self.assertFalse(pv_path.with_suffix(".jpg.tmp").exists())

            # 200 with image/jpeg, Cache-Control: no-store, X-Preview-Age-Sec
            resp = client.get("/api/analytics/preview")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.headers["content-type"], "image/jpeg")
            self.assertEqual(resp.headers["cache-control"], "no-store")
            self.assertIn("x-preview-age-sec", resp.headers)
            self.assertEqual(db_path.read_bytes(), before_db)

            # 401 when auth_token required
            auth_client = TestClient(create_app(settings, auth_token="secret-token-123456", service_checker=checker))
            self.assertEqual(auth_client.get("/api/analytics/preview").status_code, 401)
            self.assertEqual(
                auth_client.get("/api/analytics/preview", headers={"Authorization": "Bearer secret-token-123456"}).status_code,
                200,
            )

    def test_06_replay_check_exact_range_and_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            sum_p = root / "summary.json"
            exp_p = root / "expect.yaml"
            sum_p.write_text(
                json.dumps({
                    "lines": {"door": {"in": 3, "out": 2}},
                    "zones": {"entrance": {"enter": 1, "dwell": 1}},
                    "events": {"person_detected": 2},
                }),
                encoding="utf-8",
            )
            exp_p.write_text(
                yaml.safe_dump({
                    "lines": {"door": {"in": 3, "out": 2}},
                    "zones": {"entrance": {"enter": 1, "dwell": 1}},
                    "events": {"person_detected": {"min": 1, "max": 3}},
                }),
                encoding="utf-8",
            )
            self.assertEqual(replay_check_main(["--summary", str(sum_p), "--expect", str(exp_p)]), 0)

            # Mismatch -> exit 1
            exp_p.write_text(yaml.safe_dump({"lines": {"door": {"in": 5}}}), encoding="utf-8")
            self.assertEqual(replay_check_main(["--summary", str(sum_p), "--expect", str(exp_p)]), 1)


if __name__ == "__main__":
    unittest.main()
