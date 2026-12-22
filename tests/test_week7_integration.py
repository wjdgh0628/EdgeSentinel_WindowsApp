"""End-to-end integration tests for Week 7 analytics (no camera, NPU, or MQTT broker required)."""

import copy
import json
import logging
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import yaml

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from ai_engine.main import check_startup_config
from ai_engine.pipeline import FramePipeline
from analytics.status import write_analytics_status
from backend.app import create_app
from backend.settings import BackendSettings
from database.event_repository import EventRepository
from database.models import Event
from event_manager.snapshot_manager import SnapshotManager
from iot_gateway.uplink import UplinkBridge
from system_monitor.retention import remove_snapshot_files
from system_monitor.system_status import ServiceChecker, build_system_status, read_shm_sources
from tests.test_week5_integration import FakeUplinkMqtt
from tests.test_week7_replay import FakeDetector

KST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parents[1]


def _make_cfg(mode: str = "track"):
    return {
        "device_id": "orangepi-01",
        "camera": {"id": "cam-01", "device_index": 0, "width": 640, "height": 360, "fps": 15},
        "detector": {"model_path": "/fake/model", "confidence": 0.25, "image_size": 640},
        "events": {
            "mode": mode,
            "min_confidence": 0.5,
            "classes": ["person", "bicycle", "car"],
            "class_thresholds": {"person": 0.5},
            "cooldown_sec": 10.0,
            "iou_threshold": 0.3,
        },
        "storage": {"db_path": "data/edgesentinel.db", "snapshot_dir": "data/events", "jpeg_quality": 70},
        "analytics": {
            "tracker": {
                "iou_threshold": 0.3,
                "max_center_dist_ratio": 0.5,
                "min_hits": 3,
                "max_missed_sec": 1.0,
            },
            "zone_min_frames": 3,
            "zone_exit_grace_sec": 2.0,
            "line_rearm_sec": 2.0,
            "line_max_gap_sec": 0.5,
            "line_hysteresis": 0.02,
            "line_snapshots": False,
            "status_interval_sec": 1.0,
            "preview": {"enabled": True, "interval_sec": 2.0, "width": 320, "jpeg_quality": 70},
            "zones": [
                {
                    "id": "entrance",
                    "name": "출입구",
                    "polygon": [[0.20, 0.20], [0.60, 0.20], [0.60, 0.80], [0.20, 0.80]],
                    "classes": ["person"],
                    "enter_event": True,
                    "dwell_sec": 20.0,
                    "exit_event": False,
                }
            ],
            "lines": [
                {
                    "id": "door",
                    "name": "출입문",
                    "points": [[0.75, 0.10], [0.75, 0.90]],
                    "in_point": [0.90, 0.50],
                    "classes": ["person"],
                }
            ],
        },
    }


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestWeek7Integration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.shm_dir = self.root / "shm"
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        self.repo = EventRepository(self.db_path)
        self.snaps = SnapshotManager(self.root, "data/events", jpeg_quality=70)
        self.t0 = datetime(2026, 12, 22, 10, 0, 0, tzinfo=KST)
        self.now_dt = self.t0 + timedelta(seconds=35)
        self.frame = np.zeros((360, 640, 3), dtype=np.uint8)

        cfg = _make_cfg("track")
        self.settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            shm_dir=self.shm_dir,
            status_stale_sec=30.0,
            events_mode="track",
            analytics_zones=cfg["analytics"]["zones"],
            analytics_lines=cfg["analytics"]["lines"],
        )
        self.checker = MagicMock(spec=ServiceChecker)
        self.checker.check.return_value = {
            "edgesentinel-ai": "active",
            "edgesentinel-monitor": "active",
            "edgesentinel-recovery": "active",
            "edgesentinel-gateway": "active",
            "edgesentinel-backend": "active",
        }
        self.client = TestClient(
            create_app(self.settings, service_checker=self.checker, clock=lambda: self.now_dt)
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _run_sequence(self, pipe: FramePipeline, frame_map, total_frames: int, fps: float = 15.0):
        det = FakeDetector(frame_map)
        all_events = []
        last_dt = self.t0
        for idx in range(total_frames):
            t_sec = idx / fps
            cur_dt = self.t0 + timedelta(seconds=t_sec)
            last_dt = cur_dt
            dets = det.detect(self.frame)
            evs = pipe.process(self.frame, dets, det.last_inference_ms, now_mono=t_sec, now_dt=cur_dt)
            all_events.extend(evs)
        payload = pipe.status_payload(
            fps=fps,
            infer_ms_avg=1.5,
            analytics_ms_avg=0.5,
            preview_ms=2.1,
            updated_at=last_dt.isoformat(timespec="milliseconds"),
            instance_id="inst-int",
        )
        write_analytics_status(self.shm_dir / "analytics.json", payload)
        return all_events, payload

    def test_01_full_flow_zone_line_uplink_status_backend(self):
        # 15fps, 32s (480 frames):
        # Person A: enters from left, stands in entrance (x=256, y=180..250 -> foot (0.40, 0.69)) for 25s (f 0..375), then exits left
        # Person B: crosses door (x=480, norm 0.75) from left to right (in) around f 150..210, briefly overlapping A at f 150..154 (0.3s)
        def _seq(f: int):
            dets = []
            # Person A
            if f < 30:
                ax = 60 + f * 6.5  # walks into entrance
                dets.append({"class_name": "person", "confidence": 0.90, "bbox": [ax - 25, 140, ax + 25, 250]})
            elif f < 405:  # 25s inside entrance
                dets.append({"class_name": "person", "confidence": 0.90, "bbox": [230, 140, 280, 250]})
            elif f < 440:  # leaves to the left
                ax = 255 - (f - 405) * 6.5
                dets.append({"class_name": "person", "confidence": 0.90, "bbox": [ax - 25, 140, ax + 25, 250]})

            # Person B: briefly overlaps A around f=150..154 (5 frames = 0.33s), then walks right across door (x=480)
            if 150 <= f < 155:
                dets.append({"class_name": "person", "confidence": 0.88, "bbox": [240, 195, 290, 305]})
            elif 155 <= f < 230:
                bx = 295 + (f - 155) * 4.0  # 295 -> 595 (crosses x=480 cleanly)
                dets.append({"class_name": "person", "confidence": 0.88, "bbox": [bx - 25, 195, bx + 25, 305]})
            return dets

        cfg = _make_cfg("track")
        pipe = FramePipeline(cfg, "cam-01", self.repo, self.snaps, since_iso=self.t0.isoformat(timespec="milliseconds"))
        events, an_payload = self._run_sequence(pipe, _seq, total_frames=480, fps=15.0)

        by_type = {}
        for ev in events:
            by_type.setdefault(ev.event_type, []).append(ev)

        self.assertEqual(len(by_type.get("person_detected", [])), 2)
        self.assertEqual(len(by_type.get("zone_enter", [])), 1)
        self.assertEqual(len(by_type.get("zone_dwell", [])), 1)
        self.assertEqual(len(by_type.get("line_cross", [])), 1)
        self.assertEqual(by_type["line_cross"][0].details["direction"], "in")

        tid_a = by_type["zone_enter"][0].details["track_id"]
        tid_b = by_type["line_cross"][0].details["track_id"]
        self.assertNotEqual(tid_a, tid_b)
        self.assertEqual(by_type["zone_dwell"][0].details["track_id"], tid_a)
        det_tids = {e.details["track_id"] for e in by_type["person_detected"]}
        self.assertEqual(det_tids, {tid_a, tid_b})

        # Fake uplink forwards all 5 events with zero duplicates
        fake_up = FakeUplinkMqtt(connected=True)
        bridge = UplinkBridge(
            mqtt_client=fake_up,
            repository=self.repo,
            topic_prefix="edgesentinel/{device_id}",
            device_id="orangepi-01",
            clock=lambda: 100.0,
            max_backlog_age_hours=72.0,
            wall_clock=lambda: self.now_dt,
        )
        bridge.step()
        fake_up.ack_all()
        bridge.poll()
        bridge.step()  # second step must not duplicate
        forwarded_ids = [p["event_id"] for _, p, _ in fake_up.published]
        self.assertEqual(len(forwarded_ids), 5)
        self.assertEqual(len(set(forwarded_ids)), 5)

        # analytics.json and build_system_status
        self.assertEqual(an_payload["lines"]["door"]["in"], 1)
        (self.shm_dir / "health.json").write_text(
            json.dumps({"timestamp": self.now_dt.isoformat(timespec="seconds"), "status": "ok", "ai_engine": "ok", "instance_id": "inst-int"}),
            encoding="utf-8",
        )
        sources = read_shm_sources(self.shm_dir)
        sys_st = build_system_status(
            sources=sources,
            services=self.checker.check(),
            now_dt=self.now_dt,
            device_id="orangepi-01",
            stale_sec=30.0,
        )
        self.assertIsNotNone(sys_st["components"]["ai_engine"].get("analytics"))
        self.assertEqual(sys_st["components"]["ai_engine"]["analytics"]["lines"]["door"]["in"], 1)

        # Backend APIs match DB
        rl = self.client.get("/api/analytics/lines?bucket=hour").json()
        self.assertEqual(rl["totals"][0]["count"], 1)
        self.assertEqual(rl["totals"][0]["direction"], "in")

        rz = self.client.get("/api/analytics/zones").json()
        self.assertEqual(rz["items"][0]["enter"], 1)
        self.assertEqual(rz["items"][0]["dwell"], 1)

        re_a = self.client.get(f"/api/events?track_id={tid_a}").json()
        self.assertEqual(len(re_a["items"]), 3)  # person_detected + zone_enter + zone_dwell
        re_b = self.client.get(f"/api/events?track_id={tid_b}").json()
        self.assertEqual(len(re_b["items"]), 2)  # person_detected + line_cross

        rs = self.client.get("/api/stats?date=2026-12-22").json()
        self.assertEqual(rs["zone_enter"], 1)
        self.assertEqual(rs["zone_dwell"], 1)
        self.assertEqual(rs["line_cross"], 1)
        self.assertEqual(rs["line_in"], 1)
        self.assertEqual(rs["line_out"], 0)

    def test_02_occlusion_in_zone_preserves_track_and_dwell(self):
        # 15fps, 22s (330 frames): Person A stands in entrance, occluded for 0.6s (9 frames: f 120..128)
        def _seq(f: int):
            if 120 <= f < 129:
                return []
            return [{"class_name": "person", "confidence": 0.90, "bbox": [230, 140, 280, 250]}]

        pipe = FramePipeline(_make_cfg("track"), "cam-01", self.repo, self.snaps)
        events, _ = self._run_sequence(pipe, _seq, total_frames=330, fps=15.0)

        types = [e.event_type for e in events]
        self.assertEqual(types.count("person_detected"), 1)
        self.assertEqual(types.count("zone_enter"), 1)
        self.assertEqual(types.count("zone_dwell"), 1)
        tids = {e.details["track_id"] for e in events}
        self.assertEqual(len(tids), 1)

    def test_03_restart_resets_tracker_and_reemits_events(self):
        # Standing person in zone; restarting FramePipeline (new tracker/zone/line objects) re-emits 1 person_detected + 1 zone_enter
        seq = {f: [{"class_name": "person", "confidence": 0.90, "bbox": [230, 140, 280, 250]}] for f in range(30)}
        cfg = _make_cfg("track")

        p1 = FramePipeline(cfg, "cam-01", self.repo, self.snaps)
        evs1, _ = self._run_sequence(p1, seq, total_frames=30, fps=15.0)
        self.assertEqual([e.event_type for e in evs1].count("person_detected"), 1)
        self.assertEqual([e.event_type for e in evs1].count("zone_enter"), 1)

        # Simulate process restart with fresh pipeline
        p2 = FramePipeline(cfg, "cam-01", self.repo, self.snaps)
        evs2, _ = self._run_sequence(p2, seq, total_frames=30, fps=15.0)
        self.assertEqual([e.event_type for e in evs2].count("person_detected"), 1)
        self.assertEqual([e.event_type for e in evs2].count("zone_enter"), 1)

    def test_04_filter_mode_regression(self):
        seq = {f: [{"class_name": "person", "confidence": 0.90, "bbox": [230, 140, 280, 250]}] for f in range(60)}
        now_box = [0.0]
        cfg = _make_cfg("filter")
        pipe = FramePipeline(cfg, "cam-01", self.repo, self.snaps, clock=lambda: now_box[0])
        det = FakeDetector(seq)
        evs = []
        for idx in range(60):
            now_box[0] = idx / 15.0
            evs.extend(pipe.process(self.frame, det.detect(self.frame), 1.5, now_mono=now_box[0], now_dt=self.t0 + timedelta(seconds=now_box[0])))
        an = pipe.status_payload(15.0, 1.5, 0.0, None, self.now_dt.isoformat(timespec="milliseconds"), "inst-f")
        write_analytics_status(self.shm_dir / "analytics.json", an)

        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0].event_type, "person_detected")
        self.assertEqual(an["mode"], "filter")
        self.assertEqual(an["zones"], {})
        self.assertEqual(an["lines"], {})

    def test_05_retention_cleanup_coexists_with_analytics_lines(self):
        old_dt = self.now_dt - timedelta(days=31)
        new_dt = self.now_dt - timedelta(hours=2)

        for eid, et, dt, det in (
            ("old-lc", "line_cross", old_dt, {"line_id": "door", "direction": "in", "track_id": 1}),
            ("old-zd", "zone_dwell", old_dt, {"zone_id": "entrance", "track_id": 1, "dwell_sec": 22.0}),
            ("new-lc", "line_cross", new_dt, {"line_id": "door", "direction": "in", "track_id": 2}),
        ):
            self.repo.save(
                Event(
                    event_id=eid,
                    event_type=et,
                    class_name="person",
                    confidence=0.9,
                    bbox=[0, 0, 10, 10],
                    camera_id="cam-01",
                    captured_at=dt.isoformat(timespec="milliseconds"),
                    inference_ms=40.0,
                    details=det,
                )
            )

        cutoff = (self.now_dt - timedelta(days=30)).isoformat(timespec="milliseconds")
        res = self.repo.delete_events_before(cutoff)
        remove_snapshot_files(self.root, res["snapshot_paths"])
        self.assertEqual(res["deleted"], 2)

        rl = self.client.get("/api/analytics/lines?bucket=hour").json()
        self.assertEqual(len(rl["totals"]), 1)
        self.assertEqual(rl["totals"][0]["count"], 1)

    def test_06_config_validation_rejects_bad_geometry(self):
        logger = logging.getLogger("test.w7.cfg")

        # Self-intersecting polygon (bowtie)
        cfg_bad_zone = _make_cfg("track")
        cfg_bad_zone["analytics"]["zones"][0]["polygon"] = [[0.2, 0.2], [0.6, 0.8], [0.6, 0.2], [0.2, 0.8]]
        self.assertEqual(check_startup_config(cfg_bad_zone, logger), 2)

        # in_point collinear with line segment
        cfg_bad_line = _make_cfg("track")
        cfg_bad_line["analytics"]["lines"][0]["in_point"] = [0.75, 0.50]
        self.assertEqual(check_startup_config(cfg_bad_line, logger), 2)

    @unittest.skipUnless(
        (ROOT / "data" / "clips" / "vtest_dets_yolo26n_w3.jsonl").is_file(),
        "vtest detection dump not present",
    )
    def test_07_vtest_dump_regression(self):
        from scripts.tune_tracker import load_detections_jsonl, run_from_dump

        cfg = yaml.safe_load((ROOT / "config" / "replay_vtest.yaml").read_text(encoding="utf-8"))
        recs = load_detections_jsonl(ROOT / "data" / "clips" / "vtest_dets_yolo26n_w3.jsonl")
        res = run_from_dump(recs, cfg)
        self.assertEqual(res["lines"]["walkway"]["in"], 4)
        self.assertEqual(res["lines"]["walkway"]["out"], 9)
        self.assertEqual(res["events"].get("person_detected"), 73)
        self.assertEqual(res["zones"]["plaza"]["enter"], 44)
        self.assertEqual(res["zones"]["plaza"]["dwell"], 6)


if __name__ == "__main__":
    unittest.main()
