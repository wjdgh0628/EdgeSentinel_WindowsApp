"""Unit tests for Week 7 Day 1: lightweight IoU tracker and track-based camera events."""

import copy
import subprocess
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from analytics.tracker import IouTracker
from event_manager.event_filter import EventFilter
from event_manager.event_manager import EventManager
from system_monitor.config_check import validate_config

KST = timezone(timedelta(hours=9))
DT_15FPS = 1.0 / 15.0


def _det(cls: str, conf: float, box):
    return {"class_name": cls, "confidence": conf, "bbox": list(box)}


class TestWeek7Day1Tracker(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_01_straight_line_person_30_frames_confirmed_from_3rd(self):
        tracker = IouTracker(iou_threshold=0.3, min_hits=3, max_missed_sec=1.0)
        ids = []
        for i in range(30):
            t = i * DT_15FPS
            x1 = 100 + i * 5
            res = tracker.update([_det("person", 0.8, [x1, 100, x1 + 80, 300])], now=t)
            if i < 2:
                self.assertEqual(res, [])
            else:
                self.assertEqual(len(res), 1)
                ids.append(res[0].track_id)
        self.assertEqual(set(ids), {1})
        self.assertEqual(tracker.tracks_created, 1)

    def test_02_single_frame_false_positive_not_confirmed(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        em = EventManager("cam-01", EventFilter(10.0, 0.3), min_confidence=0.5, classes=["person"])

        r0 = tracker.update([_det("person", 0.9, [50, 50, 130, 250])], now=0.0)
        self.assertEqual(r0, [])
        self.assertEqual(em.process_tracks(r0, 50.0, now_mono=0.0), [])

        r1 = tracker.update([], now=DT_15FPS)
        self.assertEqual(r1, [])
        self.assertEqual(em.created_count, 0)

    def test_03_short_occlusion_0_5s_keeps_same_id(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        t = 0.0
        for _ in range(5):
            res = tracker.update([_det("person", 0.85, [100, 100, 180, 300])], now=t)
            t += DT_15FPS
        tid_before = res[0].track_id

        # 0.5s occlusion (no detections)
        for _ in range(7):
            self.assertEqual(tracker.update([], now=t), [])
            t += DT_15FPS

        res_after = tracker.update([_det("person", 0.85, [110, 100, 190, 300])], now=t)
        self.assertEqual(len(res_after), 1)
        self.assertEqual(res_after[0].track_id, tid_before)

    def test_04_long_occlusion_1_5s_assigns_new_id_and_reports_removed(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        t = 0.0
        for _ in range(4):
            res = tracker.update([_det("person", 0.85, [100, 100, 180, 300])], now=t)
            t += DT_15FPS
        tid_old = res[0].track_id

        # 1.5s without detections -> old track removed
        removed_ids = []
        for _ in range(23):
            tracker.update([], now=t)
            removed_ids.extend(tr.track_id for tr in tracker.removed())
            t += DT_15FPS
        self.assertIn(tid_old, removed_ids)
        self.assertEqual(tracker.active_tracks(), [])

        # Reappears -> needs min_hits=3 and gets new ID
        for _ in range(3):
            res_new = tracker.update([_det("person", 0.85, [100, 100, 180, 300])], now=t)
            t += DT_15FPS
        self.assertEqual(len(res_new), 1)
        self.assertNotEqual(res_new[0].track_id, tid_old)

    def test_05_two_crossing_people_keep_distinct_ids(self):
        tracker = IouTracker(iou_threshold=0.3, min_hits=3, max_missed_sec=1.0)
        # Person A moves left->right at y=[100..260], Person B moves right->left at y=[150..310]
        # Vertical offset keeps cross-person IoU low while same-person frame-to-frame IoU stays high.
        id_a = None
        id_b = None
        for i in range(25):
            t = i * DT_15FPS
            ax1 = 100 + i * 15
            bx1 = 460 - i * 15
            res = tracker.update(
                [
                    _det("person", 0.9, [ax1, 100, ax1 + 60, 260]),
                    _det("person", 0.9, [bx1, 150, bx1 + 60, 310]),
                ],
                now=t,
            )
            if i >= 2:
                self.assertEqual(len(res), 2)
                by_y = {tr.bbox[1]: tr.track_id for tr in res}
                if id_a is None:
                    id_a, id_b = by_y[100], by_y[150]
                    self.assertNotEqual(id_a, id_b)
                else:
                    self.assertEqual(by_y[100], id_a)
                    self.assertEqual(by_y[150], id_b)

    def test_06_different_classes_same_bbox_never_match(self):
        tracker = IouTracker(min_hits=1, max_missed_sec=1.0)
        box = [100, 100, 220, 260]
        r1 = tracker.update([_det("person", 0.9, box)], now=0.0)
        r2 = tracker.update([_det("car", 0.9, box)], now=DT_15FPS)
        self.assertEqual(len(r1), 1)
        self.assertEqual(len(r2), 1)
        self.assertNotEqual(r1[0].track_id, r2[0].track_id)
        self.assertEqual(r1[0].class_name, "person")
        self.assertEqual(r2[0].class_name, "car")

    def test_07_fast_movement_zero_iou_matched_by_center_distance(self):
        tracker = IouTracker(iou_threshold=0.3, max_center_dist_ratio=0.5, min_hits=1, max_missed_sec=1.0)
        # Box 100x200 -> diagonal = sqrt(100^2 + 200^2) ~= 223.6; 0.4 * diag ~= 89.4
        # Wait: width 80, height 200 -> diag = 215.4; move dx=85 -> IoU=0 (85 > 80), dist=85 <= 0.5*215.4=107.7
        r1 = tracker.update([_det("person", 0.8, [100, 100, 180, 300])], now=0.0)
        r2 = tracker.update([_det("person", 0.8, [185, 100, 265, 300])], now=DT_15FPS)
        self.assertEqual(len(r2), 1)
        self.assertEqual(r2[0].track_id, r1[0].track_id)

    def test_08_process_tracks_once_per_track_threshold_and_class_filter(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        em = EventManager(
            "cam-01",
            EventFilter(10.0, 0.3),
            min_confidence=0.5,
            classes=["person"],
            class_thresholds={"person": 0.6},
        )
        base_dt = datetime(2026, 12, 21, 16, 0, 0, tzinfo=KST)
        created = []

        # 30 frames: first 5 frames conf=0.45 (<0.6), frames 5..29 conf=0.8 (>=0.6), plus non-target "dog"
        for i in range(30):
            t = i * DT_15FPS
            conf = 0.45 if i < 5 else 0.8
            tracks = tracker.update(
                [
                    _det("person", conf, [100, 100, 180, 300]),
                    _det("dog", 0.95, [300, 100, 360, 200]),
                ],
                now=t,
            )
            evs = em.process_tracks(tracks, 50.0, now_mono=t, now_dt=base_dt + timedelta(seconds=t))
            created.extend(evs)

        self.assertEqual(len(created), 1)
        ev = created[0]
        self.assertEqual(ev.event_type, "person_detected")
        self.assertEqual(ev.details["track_id"], 1)
        self.assertIn("first_seen_at", ev.details)
        self.assertEqual(em.created_count, 1)
        # Frames 6..29 (24 frames) suppressed after event created on frame 5
        self.assertEqual(em.suppressed_count, 24)

    def test_09_expired_track_reappearing_creates_second_event(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        em = EventManager("cam-01", EventFilter(10.0, 0.3), min_confidence=0.5, classes=["person"])

        t = 0.0
        for _ in range(4):
            tr = tracker.update([_det("person", 0.8, [100, 100, 180, 300])], now=t)
            em.process_tracks(tr, 50.0, now_mono=t)
            t += DT_15FPS
        self.assertEqual(em.created_count, 1)

        # Expire (>1.0s)
        t += 1.5
        tracker.update([], now=t)
        t += DT_15FPS

        # New track appears and confirms
        for _ in range(3):
            tr = tracker.update([_det("person", 0.8, [100, 100, 180, 300])], now=t)
            em.process_tracks(tr, 50.0, now_mono=t)
            t += DT_15FPS
        self.assertEqual(em.created_count, 2)

    def test_10_analytics_import_isolation_stdlib_only(self):
        code = (
            "import sys; import analytics; import analytics.tracker; import analytics.geometry; "
            "forbidden = [m for m in ('cv2', 'ultralytics', 'paho', 'yaml', 'numpy') if m in sys.modules]; "
            "print(','.join(forbidden)); sys.exit(1 if forbidden else 0)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(self.ROOT),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Forbidden modules loaded: {proc.stdout} {proc.stderr}")

    def test_11_performance_50_detections_100_frames_under_5ms(self):
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        t0 = time.perf_counter()
        for f in range(100):
            dets = [
                _det("person", 0.8, [j * 20 + f, 50 + (j % 5) * 100, j * 20 + f + 18, 120 + (j % 5) * 100])
                for j in range(50)
            ]
            tracker.update(dets, now=f * DT_15FPS)
        avg_ms = (time.perf_counter() - t0) * 1000.0 / 100.0
        print(f" [perf 50 dets x 100 frames: avg={avg_ms:.3f}ms/frame]", end="")
        self.assertLess(avg_ms, 5.0)

    def test_12_config_check_events_mode_and_tracker_params(self):
        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(validate_config(base), [])

        c1 = copy.deepcopy(base)
        c1["events"]["mode"] = "bogus"
        self.assertTrue(validate_config(c1))

        c2 = copy.deepcopy(base)
        c2["analytics"]["tracker"]["min_hits"] = 0
        self.assertTrue(validate_config(c2))



    def test_13_flicker_2_of_3_frames_confirms_and_emits_once(self):
        # 12fps, 120 frames (10s), detected on 2 of every 3 frames
        # Note: a 1-frame false positive repeating at the same spot every 0.9s (< max_missed_sec)
        # 3 times may also confirm; this is accepted trade-off for intermittent real detections.
        dt = 1.0 / 12.0
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        em = EventManager("cam-01", EventFilter(10.0, 0.3), min_confidence=0.5, classes=["person"])
        for i in range(120):
            t = i * dt
            dets = [_det("person", 0.7, [100, 100, 180, 300])] if (i % 3 != 2) else []
            tracks = tracker.update(dets, now=t)
            em.process_tracks(tracks, 50.0, now_mono=t)
        self.assertEqual(tracker.tracks_created, 1)
        self.assertEqual(em.created_count, 1)

    def test_14_flicker_1_of_2_frames_confirms_and_emits_once(self):
        dt = 1.0 / 12.0
        tracker = IouTracker(min_hits=3, max_missed_sec=1.0)
        em = EventManager("cam-01", EventFilter(10.0, 0.3), min_confidence=0.5, classes=["person"])
        for i in range(120):
            t = i * dt
            dets = [_det("person", 0.7, [100, 100, 180, 300])] if (i % 2 == 0) else []
            tracks = tracker.update(dets, now=t)
            em.process_tracks(tracks, 50.0, now_mono=t)
        self.assertEqual(tracker.tracks_created, 1)
        self.assertEqual(em.created_count, 1)

    def test_15_ai_engine_check_startup_config_rejects_invalid_min_hits(self):
        import logging
        from ai_engine.main import check_startup_config

        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        logger = logging.getLogger("test.ai_startup_cfg")
        self.assertEqual(check_startup_config(base, logger), 0)

        bad = copy.deepcopy(base)
        bad["analytics"]["tracker"]["min_hits"] = 0
        self.assertEqual(check_startup_config(bad, logger), 2)


if __name__ == "__main__":
    unittest.main()
