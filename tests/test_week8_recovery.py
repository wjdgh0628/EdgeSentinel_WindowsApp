"""Week 8 recovery fixes: DB lock must not stall the AI loop; repeated inference failure must restart it.

``main()`` runs for real with a fake camera/detector and a temporary project root, so the live
service, its database, and its /dev/shm files are never touched.
"""

import argparse
import contextlib
import signal
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

from ai_engine import main as ai_main
from database.event_repository import EventRepository
from database.models import Event
from event_manager.publisher import EventPublisher
from system_monitor import health

ROOT = Path(__file__).resolve().parents[1]


class FakeCamera:
    on_open = None

    def __init__(self, **kwargs):
        pass

    def open(self):
        if FakeCamera.on_open:
            FakeCamera.on_open()
        return True

    def read_frame(self):
        time.sleep(0.01)
        return True, np.zeros((720, 1280, 3), dtype=np.uint8)

    def get_stats(self):
        return {}

    def release(self):
        pass


class FakeDetector:
    people = 0
    fail = False

    def __init__(self, **kwargs):
        self.last_inference_ms = 1.0

    def detect(self, frame):
        if FakeDetector.fail:
            raise RuntimeError("simulated NPU failure")
        return [
            {"class_name": "person", "confidence": 0.9, "bbox": [i * 150, 10, i * 150 + 60, 150]}
            for i in range(FakeDetector.people)
        ]

    def get_backend_info(self):
        return {"using_dx_m1_npu": True}

    def close(self):
        pass


def run_ai_loop(root: Path, duration: float, busy_timeout: float, people=0, fail=False, on_open=None):
    """Run ai_engine.main.main() and return (heartbeat file, longest gap between heartbeats in seconds)."""
    cfg = ai_main.load_config(ROOT / "config" / "config.yaml")
    cfg["mqtt"]["enabled"] = False
    cfg["storage"]["busy_timeout_sec"] = busy_timeout
    args = argparse.Namespace(
        config=None, source=None, allow_cpu=False, conf=None, show=False, no_show=True, duration=duration
    )
    hb_path = root / "heartbeat.json"
    beats = []

    def beat(_path, *a, **kw):
        beats.append(time.monotonic())
        health.write_heartbeat(hb_path, *a, **kw)

    FakeCamera.on_open, FakeDetector.people, FakeDetector.fail = on_open, people, fail
    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        with contextlib.ExitStack() as stack:
            for name, value in {
                "PROJECT_ROOT": root,
                "parse_args": lambda: args,
                "load_config": lambda _p: cfg,
                "setup_logging": lambda _c: MagicMock(),
                "CameraManager": FakeCamera,
                "NpuDetector": FakeDetector,
                "write_heartbeat": beat,
                "write_preview_atomic": MagicMock(),
                "write_analytics_status": MagicMock(),
            }.items():
                stack.enter_context(patch.object(ai_main, name, value))
            ai_main.main()
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)
    beats.append(time.monotonic())
    return hb_path, max(b - a for a, b in zip(beats, beats[1:]))


def make_event(i: int) -> Event:
    return Event(
        event_id=f"ev-{i}", event_type="person_detected", class_name="person", confidence=0.9,
        bbox=[0, 0, 1, 1], camera_id="cam-01", captured_at=f"2026-12-22T12:00:{i:02d}.000+09:00", inference_ms=1.0,
    )


class RecoveryTestCase(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.locker = None

    def lock(self, db_path):
        self.locker = sqlite3.connect(str(db_path), timeout=1.0, isolation_level=None)
        self.addCleanup(self.locker.close)
        self.locker.execute("BEGIN IMMEDIATE")

    def unlock(self):
        self.locker.execute("ROLLBACK")


class TestDbLock(RecoveryTestCase):
    def test_01_locked_db_does_not_stall_ai_loop(self):
        """Eight new people in one frame used to wait busy_timeout eight times in a row."""
        db = self.root / "data" / "edgesentinel.db"
        _, gap = run_ai_loop(self.root, 4.0, busy_timeout=0.5, people=8, on_open=lambda: self.lock(db))
        self.unlock()
        self.assertLess(gap, 2.5)

        spooled = {p.stem for p in (self.root / "data" / "spool").glob("*.json")}
        self.assertGreaterEqual(len(spooled), 8)
        # Nothing is lost: the next run moves every spooled event into the DB.
        run_ai_loop(self.root, 0.5, busy_timeout=0.5)
        repo = EventRepository(db)
        self.assertTrue(all(repo.get(eid) for eid in list(spooled)[:20]))

    def test_02_backoff_skips_then_recovers(self):
        repo = EventRepository(self.root / "t.db", busy_timeout_sec=0.2, lock_backoff_sec=0.5)
        self.lock(self.root / "t.db")
        self.assertFalse(repo.save(make_event(0)))
        self.assertTrue(repo.db_blocked)
        t0 = time.monotonic()
        self.assertFalse(repo.save(make_event(1)))
        self.assertLess(time.monotonic() - t0, 0.1)
        self.unlock()
        time.sleep(0.55)
        self.assertFalse(repo.db_blocked)
        self.assertTrue(repo.save(make_event(1)))

    def test_03_backoff_is_off_by_default(self):
        repo = EventRepository(self.root / "t.db", busy_timeout_sec=0.1)
        self.lock(self.root / "t.db")
        self.assertFalse(repo.save(make_event(0)))
        self.assertFalse(repo.db_blocked)
        self.unlock()
        self.assertTrue(repo.save(make_event(0)))

    def test_04_retry_unmarked_waits_once_and_keeps_all(self):
        repo = EventRepository(self.root / "t.db", busy_timeout_sec=0.2, lock_backoff_sec=0.5)
        pub = EventPublisher(MagicMock(), repo, "t", "d")
        for i in range(7):
            repo.save(make_event(i))
            pub._record_acked_unmarked(f"ev-{i}")
        self.lock(self.root / "t.db")
        t0 = time.monotonic()
        self.assertEqual(pub.retry_unmarked(), 0)
        self.assertLess(time.monotonic() - t0, 0.6)
        self.unlock()
        time.sleep(0.55)
        self.assertEqual(pub.retry_unmarked(), 7)
        self.assertEqual(repo.unpublished(), [])

    def test_05_slow_success_also_backs_off(self):
        """Waits just under the timeout succeed, but must not add up either."""
        repo = EventRepository(self.root / "t.db", lock_backoff_sec=5.0)
        with patch("database.event_repository.SLOW_DB_SEC", 0.0):
            self.assertTrue(repo.save(make_event(0)))
        self.assertTrue(repo.db_blocked)


class TestInferenceFailure(RecoveryTestCase):
    def step(self, hb, now, limiter, reported, kill, last=None):
        from recovery_manager.main import evaluate_recovery_step

        mqtt = MagicMock()
        evaluate_recovery_step(
            hb=hb, pid=hb["pid"], now_mono=now, enable_kill=True, limiter=limiter, mqtt=mqtt,
            reported=reported, last_instance_id=last or hb["instance_id"], kill_fn=kill, wall_time=0.0, kill_times={},
        )
        return [c.args[1] for c in mqtt.publish_json.call_args_list]

    @staticmethod
    def hb(now, since, last, iid="a", **kw):
        return {"pid": 7, "instance_id": iid, "phase": "running", "loop": now, "frame": 0.0, "frames": 0,
                "infer_error_since": since, "infer_error_last": last, **kw}

    def test_11_failing_loop_reports_and_gets_killed(self):
        from recovery_manager.policy import RestartLimiter

        hb_path, _ = run_ai_loop(self.root, 3.5, busy_timeout=0.5, fail=True)
        hb = health.read_heartbeat(hb_path)
        self.assertEqual(health.evaluate(hb, hb["loop"]), "ok")
        self.assertTrue(health.inference_failing(hb, hb["loop"], timeout=1.5))

        # Same heartbeat, but with the failures spanning the real 30 s limit.
        hb["infer_error_since"] = hb["infer_error_last"] - 31.0
        kill = MagicMock()
        sent = self.step(hb, hb["loop"], RestartLimiter(), set(), kill)
        kill.assert_called_once_with(hb["pid"], signal.SIGKILL)
        self.assertEqual((sent[0]["reason"], sent[0]["action"]), ("inference_failing", "kill_for_restart"))

    def test_12_healthy_loop_reports_no_failure(self):
        hb_path, _ = run_ai_loop(self.root, 1.5, busy_timeout=0.5)
        self.assertIsNone(health.read_heartbeat(hb_path)["infer_error_since"])

    def test_13_no_restart_without_sustained_failure(self):
        now = 1000.0
        cases = {
            "short": self.hb(now, now - 20, now),
            "camera gone after failures": self.hb(now, now - 100, now - 40),
            "recovered": self.hb(now, None, None),
            "old heartbeat format": {k: v for k, v in self.hb(now, None, None).items() if "infer" not in k},
            "starting": self.hb(now, now - 60, now, phase="starting"),
        }
        for name, hb in cases.items():
            with self.subTest(name):
                self.assertFalse(health.inference_failing(hb, now))

    def test_14_tracker_resets_on_success_and_long_gap(self):
        tr = health.InferenceFailureTracker()
        tr.failure(0.0)
        tr.failure(10.0)
        self.assertEqual((tr.since, tr.last), (0.0, 10.0))
        tr.failure(100.0)  # no attempts for 90 s (camera unplugged): a new failure run
        self.assertEqual((tr.since, tr.last), (100.0, 100.0))
        tr.success()
        self.assertEqual((tr.since, tr.last), (None, None))

    def test_15_restarts_are_limited(self):
        from recovery_manager.policy import RestartLimiter

        limiter, kill, actions = RestartLimiter(), MagicMock(), []
        for i in range(4):
            now = 1000.0 + i * 60
            actions += [m["action"] for m in self.step(self.hb(now, now - 31, now, iid=str(i)), now, limiter, set(), kill)]
        self.assertEqual(actions, ["kill_for_restart"] * 3 + ["limit_reached"])
        self.assertEqual(kill.call_count, 3)


if __name__ == "__main__":
    unittest.main()
