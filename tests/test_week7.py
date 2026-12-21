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
            "import sys; import analytics; import analytics.tracker; import analytics.geometry; import analytics.zones; import analytics.lines; import analytics.status; "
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




class TestWeek7Day2ZonesAndSnapshots(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def _zone(self, zid="z1", enter=True, dwell=20.0, exit_ev=False, classes=None):
        from analytics.zones import ZoneConfig

        return ZoneConfig(
            id=zid,
            name="테스트구역",
            polygon=[(0.0, 0.5), (0.5, 0.5), (0.5, 1.0), (0.0, 1.0)],
            classes=classes if classes is not None else ["person"],
            enter_event=enter,
            dwell_sec=dwell,
            exit_event=exit_ev,
        )

    def _track(self, tid=1, cls="person", box=(100, 300, 200, 600), conf=0.85):
        from analytics.tracker import Track

        return Track(
            track_id=tid,
            class_name=cls,
            bbox=list(box),
            confidence=conf,
            best_confidence=conf,
            first_seen=0.0,
            last_seen=0.0,
            hits=3,
            streak=3,
            confirmed=True,
        )

    def test_16_point_in_polygon_inside_outside_boundary_concave(self):
        from analytics.geometry import point_in_polygon

        # Concave L-shape polygon
        l_poly = [(0, 0), (10, 0), (10, 4), (4, 4), (4, 10), (0, 10)]
        self.assertTrue(point_in_polygon((2, 2), l_poly))      # inside
        self.assertTrue(point_in_polygon((2, 8), l_poly))      # inside vertical arm
        self.assertFalse(point_in_polygon((8, 8), l_poly))     # outside concave notch
        self.assertFalse(point_in_polygon((-1, 2), l_poly))    # outside left
        self.assertTrue(point_in_polygon((0, 5), l_poly))      # on edge -> inside
        self.assertTrue(point_in_polygon((4, 4), l_poly))      # on concave vertex -> inside

    def test_17_polygon_self_intersects_bowtie_vs_rect(self):
        from analytics.geometry import polygon_self_intersects

        rect = [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5), (0.1, 0.5)]
        bowtie = [(0.1, 0.1), (0.5, 0.5), (0.5, 0.1), (0.1, 0.5)]
        self.assertFalse(polygon_self_intersects(rect))
        self.assertTrue(polygon_self_intersects(bowtie))

    def test_18_zone_entry_debounce_oscillating_vs_3_consecutive(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone()], default_classes=["person"], min_frames=3)
        tr = self._track(box=(100, 300, 200, 600))  # anchor (150, 600) inside [0..500, 500..1000]
        box_in = [100, 300, 200, 600]
        box_out = [600, 100, 700, 300]

        # Oscillate in-out-in-out -> 0 enter
        for i, bx in enumerate([box_in, box_out, box_in, box_out, box_in, box_in, box_out]):
            tr.bbox = bx
            self.assertEqual(zm.update([tr], [], (1000, 1000), now=float(i)), [])

        # 3 consecutive inside -> 1 enter
        got = []
        for i in range(3):
            tr.bbox = box_in
            got.extend(zm.update([tr], [], (1000, 1000), now=10.0 + i))
        self.assertEqual([e.kind for e in got], ["enter"])

    def test_19_zone_dwell_once_at_20s_no_repeat(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=20.0)], default_classes=["person"], min_frames=3)
        tr = self._track(box=(100, 300, 200, 600))
        all_ev = []
        # Enter starting at t=10.0 (confirmed at t=12.0, entered_at=10.0)
        for t in range(10, 45):
            all_ev.extend(zm.update([tr], [], (1000, 1000), now=float(t)))
        self.assertEqual([e.kind for e in all_ev], ["enter", "dwell"])
        dwell_ev = all_ev[1]
        self.assertGreaterEqual(dwell_ev.dwell_sec, 20.0)

    def test_20_zone_exit_and_reenter_with_exit_event(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=0.0, exit_ev=True)], default_classes=["person"], min_frames=3, exit_grace_sec=2.0)
        tr = self._track(box=(100, 300, 200, 600))
        box_in = [100, 300, 200, 600]
        box_out = [700, 100, 800, 300]

        evs = []
        # Enter (t=0,1,2 -> entered_at=0)
        for t in (0, 1, 2):
            tr.bbox = box_in
            evs.extend(zm.update([tr], [], (1000, 1000), now=float(t)))
        # Exit: outside_since=5.0, grace 2.0s completes at t=7.0 -> dwell = outside_since - entered_at = 5.0
        for t in (5, 6, 7):
            tr.bbox = box_out
            evs.extend(zm.update([tr], [], (1000, 1000), now=float(t)))
        # Re-enter (t=10,11,12)
        for t in (10, 11, 12):
            tr.bbox = box_in
            evs.extend(zm.update([tr], [], (1000, 1000), now=float(t)))

        self.assertEqual([e.kind for e in evs], ["enter", "exit", "enter"])
        self.assertEqual(evs[1].dwell_sec, 5.0)

    def test_21_zone_occlusion_keeps_state_removed_triggers_exit(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=0.0, exit_ev=True)], default_classes=["person"], min_frames=3)
        tr = self._track(box=(100, 300, 200, 600))
        for t in (0, 1, 2):
            tr.last_seen = float(t)
            zm.update([tr], [], (1000, 1000), now=float(t))
        # Occluded frames: not in tracks, not in removed -> still inside, no exit
        self.assertEqual(zm.update([], [], (1000, 1000), now=3.0), [])
        self.assertEqual(tr.meta["zones"]["z1"]["state"], "inside")
        # Track removed at t=5.0 (last_seen=2.0) -> dwell based on last_seen (2.0), not removal time (5.0)
        ex = zm.update([], [tr], (1000, 1000), now=5.0)
        self.assertEqual([e.kind for e in ex], ["exit"])
        self.assertEqual(ex[0].dwell_sec, 2.0)
        self.assertEqual(tr.meta["zones"]["z1"]["state"], "outside")

    def test_22_zone_class_filter_ignores_car_in_person_zone(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(classes=["person"])], default_classes=["person", "car"], min_frames=1)
        car = self._track(tid=2, cls="car", box=(100, 300, 200, 600))
        self.assertEqual(zm.update([car], [], (1000, 1000), now=1.0), [])

    def test_23_track_starting_inside_zone_triggers_enter(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone()], default_classes=["person"], min_frames=3)
        tr = self._track(box=(100, 300, 200, 600))
        got = []
        for t in (0, 1, 2):
            got.extend(zm.update([tr], [], (1000, 1000), now=float(t)))
        self.assertEqual([e.kind for e in got], ["enter"])

    def test_24_zone_events_to_events_schema_and_threshold_filter(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=0.0)], default_classes=["person"], min_frames=1)
        em = EventManager("cam-01", EventFilter(10.0, 0.3), min_confidence=0.5, classes=["person"], class_thresholds={"person": 0.6})
        low_tr = self._track(tid=1, cls="person", conf=0.45)
        ok_tr = self._track(tid=2, cls="person", conf=0.85)
        eligible = [tr for tr in (low_tr, ok_tr) if tr.best_confidence >= em.threshold_for(tr.class_name)]
        z_evs = zm.update(eligible, [], (1000, 1000), now=1.0)
        evs = em.zone_events_to_events(z_evs, 50.0)
        self.assertEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev.event_type, "zone_enter")
        self.assertEqual(ev.details, {"zone_id": "z1", "zone_name": "테스트구역", "track_id": 2, "dwell_sec": 0.0})

    def test_25_annotated_snapshot_preserves_original_frame_and_fallbacks_on_error(self):
        import hashlib
        import tempfile
        import cv2
        import numpy as np
        from event_manager.snapshot_manager import SnapshotManager

        with tempfile.TemporaryDirectory() as td:
            sm = SnapshotManager(Path(td), annotate_snapshots=True)
            frame = np.full((240, 320, 3), 64, dtype=np.uint8)
            before_hash = hashlib.sha256(frame.tobytes()).hexdigest()

            overlay = {
                "zones": [self._zone()],
                "tracks": [self._track(tid=1, box=(20, 30, 100, 200)), self._track(tid=2, box=(150, 40, 220, 210))],
                "target": {"bbox": [20, 30, 100, 200], "class_name": "person", "confidence": 0.85, "track_id": 1},
            }
            rel = sm.save(frame, "ev-ann", "2026-12-21T16:20:00+09:00", overlay=overlay)
            self.assertIsNotNone(rel)
            # Original frame must be completely untouched
            self.assertEqual(hashlib.sha256(frame.tobytes()).hexdigest(), before_hash)
            saved_img = cv2.imread(str(Path(td) / rel))
            self.assertIsNotNone(saved_img)
            self.assertEqual(saved_img.shape[:2], (240, 320))

            # Bad overlay -> falls back to raw frame without failing
            rel2 = sm.save(frame, "ev-bad-ov", "2026-12-21T16:20:01+09:00", overlay="not-a-dict")
            self.assertIsNotNone(rel2)
            self.assertTrue((Path(td) / rel2).is_file())

    def test_26_config_check_zone_validation_errors(self):
        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(validate_config(base), [])

        # Self-intersecting polygon
        c1 = copy.deepcopy(base)
        c1["analytics"]["zones"][0]["polygon"] = [[0.1, 0.1], [0.5, 0.5], [0.5, 0.1], [0.1, 0.5]]
        self.assertTrue(any("self-intersect" in e for e in validate_config(c1)))

        # Out-of-range coordinate
        c2 = copy.deepcopy(base)
        c2["analytics"]["zones"][0]["polygon"][0] = [1.5, 0.5]
        self.assertTrue(validate_config(c2))

        # Duplicate zone id
        c3 = copy.deepcopy(base)
        c3["analytics"]["zones"].append(dict(c3["analytics"]["zones"][0]))
        self.assertTrue(any("duplicate" in e for e in validate_config(c3)))

        # Class not in events.classes
        c4 = copy.deepcopy(base)
        c4["analytics"]["zones"][0]["classes"] = ["dog"]
        self.assertTrue(any("subset" in e for e in validate_config(c4)))

        # Negative dwell_sec
        c5 = copy.deepcopy(base)
        c5["analytics"]["zones"][0]["dwell_sec"] = -5
        self.assertTrue(validate_config(c5))

        # Invalid zone_min_frames
        c6 = copy.deepcopy(base)
        c6["analytics"]["zone_min_frames"] = 0
        self.assertTrue(validate_config(c6))

    def test_27_zone_preview_script_image_mode(self):
        import tempfile
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "in.jpg"
            out = Path(td) / "preview.jpg"
            cv2.imwrite(str(src), np.zeros((360, 640, 3), dtype=np.uint8))
            proc = subprocess.run(
                [sys.executable, str(self.ROOT / "scripts" / "zone_preview.py"), "--image", str(src), "--out", str(out)],
                cwd=str(self.ROOT),
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out.is_file())



    def test_28_edge_jitter_12px_30s_emits_1_enter_and_1_dwell(self):
        import random
        from analytics.zones import ZoneConfig, ZoneMonitor

        rng = random.Random(1)
        # Zone bottom edge at y=0.78 -> 780px on 1000px height
        z = ZoneConfig(
            id="entrance",
            name="출입구",
            polygon=[(0.25, 0.35), (0.65, 0.35), (0.65, 0.78), (0.25, 0.78)],
            classes=["person"],
            enter_event=True,
            dwell_sec=20.0,
            exit_event=True,
        )
        zm = ZoneMonitor([z], default_classes=["person"], min_frames=3, exit_grace_sec=2.0)
        tr = self._track(box=(400, 400, 500, 770))

        evs = []
        dt = 1.0 / 13.0
        for i in range(13 * 30):
            t = i * dt
            # First 5 frames solidly inside so entry confirms, then jitter +-12px around y=780 edge
            y2 = 770 if i < 5 else int(round(780 + rng.gauss(0.0, 12.0)))
            tr.bbox = [400, 400, 500, y2]
            tr.last_seen = t
            evs.extend(zm.update([tr], [], (1000, 1000), now=t))

        kinds = [e.kind for e in evs]
        self.assertEqual(kinds, ["enter", "dwell"])
        self.assertAlmostEqual(evs[1].dwell_sec, 20.0, delta=0.5)

    def test_29_real_exit_2_5s_then_reenter_emits_2_enter_and_1_exit(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=0.0, exit_ev=True)], default_classes=["person"], min_frames=3, exit_grace_sec=2.0)
        tr = self._track(box=(100, 300, 200, 600))
        box_in = [100, 300, 200, 600]
        box_out = [700, 100, 800, 300]

        evs = []
        # Enter at t=0.0..0.2
        for i in range(5):
            tr.bbox = box_in
            evs.extend(zm.update([tr], [], (1000, 1000), now=i * 0.1))
        # Leave at t=5.0 for 2.5s (t=5.0..7.5)
        for i in range(26):
            tr.bbox = box_out
            evs.extend(zm.update([tr], [], (1000, 1000), now=5.0 + i * 0.1))
        # Return at t=8.0..8.3
        for i in range(4):
            tr.bbox = box_in
            evs.extend(zm.update([tr], [], (1000, 1000), now=8.0 + i * 0.1))

        self.assertEqual([e.kind for e in evs], ["enter", "exit", "enter"])
        # dwell_sec based on outside_since (5.0) - entered_at (0.0) = 5.0
        self.assertEqual(evs[1].dwell_sec, 5.0)

    def test_30_brief_exit_1_5s_within_grace_keeps_inside_and_dwell(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=20.0, exit_ev=True)], default_classes=["person"], min_frames=3, exit_grace_sec=2.0)
        tr = self._track(box=(100, 300, 200, 600))
        box_in = [100, 300, 200, 600]
        box_out = [700, 100, 800, 300]

        evs = []
        for i in range(250):  # 25.0s at 10fps
            t = i * 0.1
            # Step out from t=10.0 to t=11.5 (1.5s < 2.0s grace)
            tr.bbox = box_out if (10.0 <= t < 11.5) else box_in
            evs.extend(zm.update([tr], [], (1000, 1000), now=t))

        self.assertEqual([e.kind for e in evs], ["enter", "dwell"])
        self.assertAlmostEqual(evs[1].dwell_sec, 20.0, delta=0.2)

    def test_31_same_scenario_7fps_and_15fps_identical_event_counts(self):
        from analytics.zones import ZoneMonitor

        def run_at(fps):
            zm = ZoneMonitor([self._zone(dwell=10.0, exit_ev=True)], default_classes=["person"], min_frames=3, exit_grace_sec=2.0)
            tr = self._track(box=(100, 300, 200, 600))
            box_in = [100, 300, 200, 600]
            box_out = [700, 100, 800, 300]
            evs = []
            dt = 1.0 / fps
            t = 0.0
            while t <= 22.0:
                # 0..12s inside (dwell at 10s), 12..13s brief out (grace), 13..15s in, 15..18s real out (exit), 18..22s re-enter
                if (12.0 <= t < 13.0) or (15.0 <= t < 18.0):
                    tr.bbox = box_out
                else:
                    tr.bbox = box_in
                evs.extend(zm.update([tr], [], (1000, 1000), now=t))
                t += dt
            return [e.kind for e in evs]

        self.assertEqual(run_at(7.0), ["enter", "dwell", "exit", "enter"])
        self.assertEqual(run_at(15.0), ["enter", "dwell", "exit", "enter"])

    def test_32_removed_track_dwell_uses_last_seen_and_config_check_grace(self):
        from analytics.zones import ZoneMonitor

        zm = ZoneMonitor([self._zone(dwell=0.0, exit_ev=True)], default_classes=["person"], min_frames=1, exit_grace_sec=2.0)
        tr = self._track(box=(100, 300, 200, 600))
        tr.last_seen = 10.0
        zm.update([tr], [], (1000, 1000), now=10.0)
        tr.last_seen = 18.5
        zm.update([tr], [], (1000, 1000), now=18.5)
        # Removed at t=20.0 (1.5s after last_seen) -> dwell should be 18.5 - 10.0 = 8.5, NOT 10.0
        ex = zm.update([], [tr], (1000, 1000), now=20.0)
        self.assertEqual(len(ex), 1)
        self.assertEqual(ex[0].dwell_sec, 8.5)

        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        c_neg = copy.deepcopy(base)
        c_neg["analytics"]["zone_exit_grace_sec"] = -0.5
        self.assertTrue(validate_config(c_neg))
        c_hi = copy.deepcopy(base)
        c_hi["analytics"]["zone_exit_grace_sec"] = 31.0
        self.assertTrue(validate_config(c_hi))




class TestWeek7Day3LinesAndLiveStatus(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def _line(self, lid="door", pts=((0.5, 0.2), (0.5, 0.8)), in_pt=(0.75, 0.5), classes=None):
        from analytics.lines import LineConfig

        return LineConfig(
            id=lid,
            name="출입문",
            points=pts,
            in_point=in_pt,
            classes=classes if classes is not None else ["person", "bicycle"],
        )

    def _make_track_with_hist(self, tid=1, cls="person", hist=(), confirmed=True, conf=0.9):
        from collections import deque
        from analytics.tracker import Track

        bx = [int(hist[-1][1]) - 20, int(hist[-1][2]) - 100, int(hist[-1][1]) + 20, int(hist[-1][2])] if hist else [0, 0, 40, 100]
        return Track(
            track_id=tid,
            class_name=cls,
            bbox=bx,
            confidence=conf,
            best_confidence=conf,
            first_seen=hist[0][0] if hist else 0.0,
            last_seen=hist[-1][0] if hist else 0.0,
            hits=3 if confirmed else 1,
            streak=3 if confirmed else 1,
            confirmed=confirmed,
            history=deque(hist, maxlen=30),
        )

    def test_33_segments_intersect_crossing_endpoint_parallel_outside(self):
        from analytics.geometry import segments_intersect

        # Proper crossing
        self.assertTrue(segments_intersect((0, 0), (10, 10), (0, 10), (10, 0)))
        # Endpoint contact (T-junction)
        self.assertTrue(segments_intersect((0, 5), (5, 5), (5, 0), (5, 10)))
        # Parallel / collinear -> False
        self.assertFalse(segments_intersect((0, 0), (10, 0), (0, 5), (10, 5)))
        self.assertFalse(segments_intersect((0, 0), (10, 0), (5, 0), (15, 0)))
        # Outside segment bounds (infinite lines would cross, segments do not)
        self.assertFalse(segments_intersect((0, 0), (10, 0), (5, 2), (5, 10)))

    def _step_track(self, lc, tr, pts, frame_size=(1000, 1000)):
        evs = []
        for t, x, y in pts:
            tr.history.append((t, float(x), float(y)))
            tr.last_seen = t
            evs.extend(lc.update([tr], frame_size, now=t))
        return evs

    def test_34_vertical_line_left_to_right_in_and_right_to_left_out(self):
        from analytics.lines import LineCounter

        lc = LineCounter([self._line()], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
        tr_in = self._make_track_with_hist(tid=1, hist=[])
        ev_in = self._step_track(lc, tr_in, [(1.0, 440, 500), (1.1, 560, 500)])
        self.assertEqual([(e.direction, e.line.id) for e in ev_in], [("in", "door")])

        tr_out = self._make_track_with_hist(tid=2, hist=[])
        ev_out = self._step_track(lc, tr_out, [(1.0, 560, 500), (1.1, 440, 500)])
        self.assertEqual([(e.direction, e.line.id) for e in ev_out], [("out", "door")])
        self.assertEqual(lc.summary_counts()["door"], {"name": "출입문", "in": 1, "out": 1})

    def test_35_crossing_outside_line_endpoints_not_counted(self):
        from analytics.lines import LineCounter

        # Line y is 200..800; track goes around above y=200 (at y=100) from left to right
        lc = LineCounter([self._line()], default_classes=["person"], hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        self.assertEqual(self._step_track(lc, tr, [(1.0, 440, 100), (1.1, 560, 100)]), [])

    def test_36_oscillating_across_line_within_rearm_sec_counts_once(self):
        from analytics.lines import LineCounter

        lc = LineCounter([self._line()], default_classes=["person"], rearm_sec=2.0, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        got = self._step_track(lc, tr, [(1.0, 440, 500), (1.1, 560, 500), (1.5, 440, 500), (1.9, 560, 500)])
        self.assertEqual([e.direction for e in got], ["in"])

    def test_37_crossing_after_rearm_sec_counts_again(self):
        from analytics.lines import LineCounter

        lc = LineCounter([self._line()], default_classes=["person"], rearm_sec=2.0, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        # Cross in at t=1.1, keep stepping on right until t=3.2 (gap <= 0.5s), then cross out at t=3.3
        pts = [(1.0, 440, 500), (1.1, 560, 500)]
        for k in range(1, 12):
            pts.append((1.1 + k * 0.2, 560, 500))
        pts.append((3.4, 440, 500))
        got = self._step_track(lc, tr, pts)
        self.assertEqual([e.direction for e in got], ["in", "out"])

    def test_38_occlusion_jump_0_6s_reanchors_then_normal_cross_counts(self):
        from analytics.lines import LineCounter

        lc = LineCounter([self._line()], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        # Seen on left at t=1.0, occluded 0.6s, reappears on right at t=1.6 -> 0 crossings
        got = self._step_track(lc, tr, [(1.0, 440, 500), (1.6, 560, 500)])
        self.assertEqual(got, [])
        # Next normal crossing right->left at t=1.7 -> counted as out
        got2 = self._step_track(lc, tr, [(1.7, 440, 500)])
        self.assertEqual([e.direction for e in got2], ["out"])

    def test_39_line_class_filter_and_unconfirmed_ignored(self):
        from analytics.lines import LineCounter

        lc = LineCounter([self._line(classes=["person"])], default_classes=["person", "car"], hysteresis=0.02)
        car = self._make_track_with_hist(tid=1, cls="car", hist=[], confirmed=True)
        unconf = self._make_track_with_hist(tid=2, cls="person", hist=[], confirmed=False)
        self.assertEqual(self._step_track(lc, car, [(1.0, 440, 500), (1.1, 560, 500)]), [])
        self.assertEqual(self._step_track(lc, unconf, [(1.0, 440, 500), (1.1, 560, 500)]), [])

    def test_40_diagonal_line_direction_with_in_point(self):
        from analytics.lines import LineCounter

        ln = self._line(lid="diag", pts=((0.2, 0.8), (0.8, 0.2)), in_pt=(0.8, 0.8))
        lc = LineCounter([ln], default_classes=["person"], hysteresis=0.02)
        t1 = self._make_track_with_hist(tid=1, hist=[])
        t2 = self._make_track_with_hist(tid=2, hist=[])
        ev1 = self._step_track(lc, t1, [(1.0, 400, 400), (1.1, 600, 600)])
        ev2 = self._step_track(lc, t2, [(1.0, 600, 600), (1.1, 400, 400)])
        self.assertEqual([(e.track.track_id, e.direction) for e in ev1 + ev2], [(1, "in"), (2, "out")])

    def test_41_line_counts_queries_and_explain_uses_idx_events_type(self):
        import sqlite3
        import tempfile
        from backend.queries import line_counts, line_counts_by_bucket
        from database.event_repository import EventRepository
        from database.models import Event

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.db"
            repo = EventRepository(db_path)
            samples = [
                ("e1", "2026-12-21T10:05:00.000+09:00", "person", "door", "in"),
                ("e2", "2026-12-21T10:15:00.000+09:00", "person", "door", "in"),
                ("e3", "2026-12-21T10:20:00.000+09:00", "bicycle", "door", "out"),
                ("e4", "2026-12-21T11:05:00.000+09:00", "person", "door", "out"),
            ]
            for eid, ts, cls, lid, d in samples:
                repo.save(
                    Event(
                        event_id=eid,
                        event_type="line_cross",
                        class_name=cls,
                        confidence=0.9,
                        bbox=[0, 0, 10, 10],
                        camera_id="cam-01",
                        captured_at=ts,
                        inference_ms=50.0,
                        details={"line_id": lid, "line_name": "출입문", "direction": d, "track_id": 1},
                    )
                )

            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            try:
                counts = line_counts(conn, "2026-12-21T00:00:00+09:00", "2026-12-22T00:00:00+09:00")
                by_key = {(r["line_id"], r["direction"], r["class_name"]): r["count"] for r in counts}
                self.assertEqual(by_key[("door", "in", "person")], 2)
                self.assertEqual(by_key[("door", "out", "bicycle")], 1)
                self.assertEqual(by_key[("door", "out", "person")], 1)

                buckets = line_counts_by_bucket(conn, "2026-12-21T00:00:00+09:00", "2026-12-22T00:00:00+09:00", bucket="hour")
                b_map = {(r["bucket"], r["direction"], r["class_name"]): r["count"] for r in buckets}
                self.assertEqual(b_map[("2026-12-21T10", "in", "person")], 2)
                self.assertEqual(b_map[("2026-12-21T11", "out", "person")], 1)

                plan = conn.execute(
                    "EXPLAIN QUERY PLAN SELECT json_extract(details_json,'$.line_id'), "
                    "json_extract(details_json,'$.direction'), class_name, COUNT(*) "
                    "FROM events WHERE event_type='line_cross' AND captured_at >= ? AND captured_at < ? GROUP BY 1,2,3",
                    ("2026-12-21T00:00:00+09:00", "2026-12-22T00:00:00+09:00"),
                ).fetchall()
                plan_str = " ".join(str(r[3]) for r in plan)
                self.assertIn("idx_events_type", plan_str)
            finally:
                conn.close()

    def test_42_analytics_json_format_atomic_write_filter_mode_and_error_safe(self):
        import json
        import tempfile
        from analytics.status import build_analytics_status, write_analytics_status

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "analytics.json"
            payload = build_analytics_status(
                updated_at="2026-12-21T16:40:00.000+09:00",
                instance_id="inst-1",
                mode="filter",
                fps=13.5,
                infer_ms_avg=58.0,
                analytics_ms_avg=0.0,
                since="2026-12-21T16:00:00.000+09:00",
            )
            self.assertEqual(payload["tracks"], {})
            self.assertEqual(payload["zones"], {})
            self.assertEqual(payload["lines"], {})
            self.assertTrue(write_analytics_status(p, payload))
            self.assertTrue(p.is_file())
            self.assertFalse(p.with_suffix(".json.tmp").exists())
            loaded = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(loaded["mode"], "filter")

            # Write failure (target is a directory) -> returns False without raising
            bad_dir = Path(td) / "is_a_dir"
            bad_dir.mkdir()
            self.assertFalse(write_analytics_status(bad_dir, payload))

    def test_43_build_system_status_analytics_summary_stale_and_missing(self):
        from system_monitor.system_status import build_system_status

        now_dt = datetime(2026, 12, 21, 16, 45, 0, tzinfo=KST)
        stamp = now_dt.isoformat(timespec="seconds")
        health = {"timestamp": stamp, "status": "ok", "ai_engine": "ok", "instance_id": "inst-1", "components": {"disk": {"status": "ok", "percent": 30}}}
        fresh_an = {
            "updated_at": stamp,
            "mode": "track",
            "fps": 13.4,
            "tracks": {"person": 2, "car": 0},
            "zones": {"entrance": {"name": "출입구", "occupancy": 1}},
            "lines": {"door": {"name": "출입문", "in": 3, "out": 2}},
        }
        st1 = build_system_status(
            sources={"health": health, "gateway_status": None, "uplink": None, "sensors": None, "analytics": fresh_an},
            services=None,
            now_dt=now_dt,
            device_id="orangepi-01",
        )
        an1 = st1["components"]["ai_engine"]["analytics"]
        self.assertEqual(an1["tracks_total"], 2)
        self.assertEqual(an1["zones_occupied"], {"entrance": 1})
        self.assertFalse(an1["stale"])
        self.assertEqual(st1["overall"], "ok")

        # Stale analytics -> stale=True, overall still ok
        stale_an = dict(fresh_an, updated_at=(now_dt - timedelta(seconds=60)).isoformat(timespec="seconds"))
        st2 = build_system_status(
            sources={"health": health, "gateway_status": None, "uplink": None, "sensors": None, "analytics": stale_an},
            services=None,
            now_dt=now_dt,
            device_id="orangepi-01",
            stale_sec=30.0,
        )
        self.assertTrue(st2["components"]["ai_engine"]["analytics"]["stale"])
        self.assertEqual(st2["overall"], "ok")

        # Missing analytics -> analytics is None, overall still ok
        st3 = build_system_status(
            sources={"health": health, "gateway_status": None, "uplink": None, "sensors": None, "analytics": None},
            services=None,
            now_dt=now_dt,
            device_id="orangepi-01",
        )
        self.assertIsNone(st3["components"]["ai_engine"]["analytics"])
        self.assertEqual(st3["overall"], "ok")

    def test_44_config_check_line_validation_and_zone_id_conflict(self):
        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(validate_config(base), [])

        # in_point lying on the line
        c1 = copy.deepcopy(base)
        c1["analytics"]["lines"][0]["in_point"] = [0.50, 0.60]
        self.assertTrue(any("not lie on the line" in e for e in validate_config(c1)))

        # line id conflicts with zone id ("entrance")
        c2 = copy.deepcopy(base)
        c2["analytics"]["lines"][0]["id"] = "entrance"
        self.assertTrue(any("duplicate" in e for e in validate_config(c2)))

        # two identical endpoints
        c3 = copy.deepcopy(base)
        c3["analytics"]["lines"][0]["points"] = [[0.5, 0.5], [0.5, 0.5]]
        self.assertTrue(any("distinct" in e for e in validate_config(c3)))

        # invalid status_interval_sec
        c4 = copy.deepcopy(base)
        c4["analytics"]["status_interval_sec"] = 0.05
        self.assertTrue(validate_config(c4))



    def test_45_exact_line_hit_step_sizes_4_5_6_7_10_20_all_count_in_once(self):
        from analytics.lines import LineCounter

        # Vertical line at x=0.5*1280 = 640px, y=0.3..0.95
        ln = self._line(lid="door", pts=((0.5, 0.3), (0.5, 0.95)), in_pt=(0.75, 0.6))
        dt = 1.0 / 13.0
        for step_px in (4, 5, 6, 7, 10, 20):
            lc = LineCounter([ln], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
            tr = self._make_track_with_hist(tid=1, hist=[])
            pts = []
            x = 500
            t = 0.0
            while x <= 780:
                pts.append((t, x, 500))
                x += step_px
                t += dt
            evs = self._step_track(lc, tr, pts, frame_size=(1280, 720))
            self.assertEqual([e.direction for e in evs], ["in"], f"Failed for step_px={step_px}")

    def test_46_standing_on_line_with_8px_jitter_30s_emits_0(self):
        import random
        from analytics.lines import LineCounter

        rng = random.Random(1)
        ln = self._line(lid="door", pts=((0.5, 0.3), (0.5, 0.95)), in_pt=(0.75, 0.6))
        lc = LineCounter([ln], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        dt = 1.0 / 13.0
        pts = [(i * dt, 640.0 + rng.gauss(0.0, 8.0), 500.0) for i in range(13 * 30)]
        evs = self._step_track(lc, tr, pts, frame_size=(1280, 720))
        self.assertEqual(evs, [])

    def test_47_enter_band_only_and_return_emits_0(self):
        from analytics.lines import LineCounter

        # Frame 1280x720 -> diag=1468.6px, 0.02*diag ~= 29.4px -> band is [610.6..669.4]
        ln = self._line(lid="door", pts=((0.5, 0.3), (0.5, 0.95)), in_pt=(0.75, 0.6))
        lc = LineCounter([ln], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        # Start outside left (580), step across 640 into right side of band (655 < 669.4), return to 580 -> 0
        evs = self._step_track(lc, tr, [(0.0, 580, 500), (0.1, 640, 500), (0.2, 655, 500), (0.3, 580, 500)], frame_size=(1280, 720))
        self.assertEqual(evs, [])

    def test_48_slow_cross_then_return_after_2s_emits_in_then_out(self):
        from analytics.lines import LineCounter

        ln = self._line(lid="door", pts=((0.5, 0.3), (0.5, 0.95)), in_pt=(0.75, 0.6))
        lc = LineCounter([ln], default_classes=["person"], rearm_sec=2.0, max_gap_sec=0.5, hysteresis=0.02)
        tr = self._make_track_with_hist(tid=1, hist=[])
        # Slowly move from 580 to 700 (step 10px at 10fps), stay at 700 for 2.5s, move back to 580
        pts = []
        t = 0.0
        for x in range(580, 710, 10):
            pts.append((t, x, 500))
            t += 0.1
        for _ in range(25):
            pts.append((t, 700, 500))
            t += 0.1
        for x in range(700, 570, -10):
            pts.append((t, x, 500))
            t += 0.1
        evs = self._step_track(lc, tr, pts, frame_size=(1280, 720))
        self.assertEqual([e.direction for e in evs], ["in", "out"])

    def test_49_config_check_line_hysteresis_bounds(self):
        base = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(validate_config(base), [])

        c_neg = copy.deepcopy(base)
        c_neg["analytics"]["line_hysteresis"] = -0.01
        self.assertTrue(validate_config(c_neg))

        c_hi = copy.deepcopy(base)
        c_hi["analytics"]["line_hysteresis"] = 0.25
        self.assertTrue(validate_config(c_hi))


if __name__ == "__main__":
    unittest.main()
