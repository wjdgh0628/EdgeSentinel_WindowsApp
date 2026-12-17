import os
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
from event_manager.spool import EventSpool
from recovery_manager.policy import RestartLimiter
from system_monitor.health import evaluate, new_instance_id, read_heartbeat, write_heartbeat
from system_monitor.retention import cleanup_snapshots

EVENT = Event(
    "e1",
    "person_detected",
    "person",
    0.9,
    [1, 2, 3, 4],
    "cam-01",
    "2026-12-21T10:00:00.000+09:00",
    snapshot_path="data/events/a.jpg",
)


class TestWeek3(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_spool_keeps_event_until_db_recovers(self):
        spool = EventSpool(self.root / "spool")
        spool.add(EVENT)
        broken = MagicMock()
        broken.get.return_value = None
        broken.save.return_value = False
        self.assertEqual(spool.flush(broken), 0)
        repo = EventRepository(self.root / "t.db")
        self.assertEqual(EventSpool(self.root / "spool").flush(repo), 1)
        self.assertEqual(repo.get("e1"), EVENT)
        self.assertEqual(list((self.root / "spool").glob("*.json")), [])

    def test_spool_memory_limit_preserves_oldest(self):
        bad_dir = self.root / "not_a_dir"
        bad_dir.write_text("block")
        spool = EventSpool(bad_dir, max_memory=2)
        e1 = Event("e1", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:00.000+09:00")
        e2 = Event("e2", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:01.000+09:00")
        e3 = Event("e3", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-21T10:00:02.000+09:00")
        self.assertTrue(spool.add(e1))
        self.assertTrue(spool.add(e2))
        self.assertFalse(spool.add(e3))
        self.assertEqual(spool.dropped_count, 1)

    def test_health_states_and_instance_id(self):
        hb_path = self.root / "heartbeat.json"
        iid = new_instance_id()
        write_heartbeat(hb_path, frames=10, last_frame=100.0, instance_id=iid)
        loaded = read_heartbeat(hb_path)
        self.assertEqual(loaded["instance_id"], iid)

        hb = {"loop": 100.0, "frame": 100.0}
        self.assertEqual(evaluate(hb, 110), "ok")
        self.assertEqual(evaluate(hb, 131), "stalled")
        self.assertEqual(evaluate({"loop": 130.0, "frame": 90.0}, 131), "degraded")
        self.assertEqual(evaluate(hb, 50), "unknown")
        self.assertEqual(evaluate(None, 50), "unknown")

    def test_retention_updates_db_before_deleting_files(self):
        (self.root / "data/events").mkdir(parents=True)
        old = self.root / "data/events/a.jpg"
        new = self.root / "data/events/b.jpg"
        old.write_bytes(b"x")
        new.write_bytes(b"x")
        os.utime(old, (0, 0))

        broken_repo = MagicMock()
        broken_repo.clear_snapshots.return_value = False
        self.assertEqual(cleanup_snapshots(self.root, "data/events", 7, 100, broken_repo), [])
        self.assertTrue(old.exists())

        repo = EventRepository(self.root / "t.db")
        repo.save(EVENT)
        removed = cleanup_snapshots(self.root, "data/events", 7, 100, repo)
        self.assertEqual(removed, ["data/events/a.jpg"])
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())
        self.assertIsNone(repo.get("e1").snapshot_path)

    def test_restart_limit(self):
        limiter = RestartLimiter(2, 600)
        self.assertEqual([limiter.allow(t) for t in (0, 1, 2, 601)], [True, True, False, True])

    def test_evaluate_starting_phase_timeout(self):
        hb = {"phase": "starting", "loop": 100.0, "frame": 100.0}
        self.assertEqual(evaluate(hb, 150.0, startup_timeout=120.0), "starting")
        self.assertEqual(evaluate(hb, 220.0, startup_timeout=120.0), "starting")
        self.assertEqual(evaluate(hb, 220.1, startup_timeout=120.0), "stalled")

    def test_mark_published_missing_event_returns_false(self):
        repo = EventRepository(self.root / "t.db")
        self.assertFalse(repo.mark_published("nonexistent-id"))
        repo.save(EVENT)
        self.assertTrue(repo.mark_published(EVENT.event_id))

    def test_publisher_acked_before_db_save_marks_later_without_resend(self):
        from event_manager.publisher import EventPublisher

        repo = EventRepository(self.root / "t.db")
        mqtt = MagicMock()
        mqtt.is_connected = True
        info = MagicMock()
        info.is_published.return_value = True
        mqtt.publish_tracked.return_value = info

        pub = EventPublisher(mqtt, repo, "edgesentinel/ai/event", "orangepi-01")
        pub.send(EVENT)
        pub.poll()  # PUBACK received while DB row does not exist yet
        self.assertEqual(mqtt.publish_tracked.call_count, 1)

        # DB recovers and row is inserted (unpublished)
        repo.save(EVENT)
        self.assertEqual(len(repo.unpublished()), 1)

        # resend_unpublished must NOT re-send because event_id is in _acked_unmarked
        pub.resend_unpublished()
        self.assertEqual(mqtt.publish_tracked.call_count, 1)

        # retry_unmarked() retries mark_published and clears unpublished
        self.assertEqual(pub.retry_unmarked(), 1)
        self.assertEqual(repo.unpublished(), [])

    def test_spool_quarantines_21_bad_files_and_flushes_valid_event(self):
        spool_dir = self.root / "spool"
        spool_dir.mkdir(parents=True)
        for i in range(21):
            (spool_dir / f"00_bad_{i:02d}.json").write_text("{corrupt", encoding="utf-8")
        spool = EventSpool(spool_dir)
        spool.add(EVENT)

        repo = EventRepository(self.root / "t.db")
        self.assertEqual(spool.flush(repo, limit=20), 1)
        self.assertEqual(repo.get(EVENT.event_id), EVENT)
        self.assertEqual(len(list((spool_dir / "bad").glob("*.json"))), 21)

    def test_recovery_deduplicates_same_instance_and_action(self):
        from recovery_manager.main import evaluate_recovery_step

        mqtt = MagicMock()
        limiter = RestartLimiter(3, 600)
        reported = set()
        hb = {"pid": 1234, "instance_id": "inst-1", "phase": "running", "loop": 100.0, "frame": 100.0}
        last_id = None
        for t in (140.0, 145.0, 150.0):
            last_id = evaluate_recovery_step(
                hb=hb,
                pid=1234,
                now_mono=t,
                enable_kill=False,
                limiter=limiter,
                mqtt=mqtt,
                reported=reported,
                last_instance_id=last_id,
                wall_time=t,
            )
        self.assertEqual(mqtt.publish_json.call_count, 1)

        # New instance_id resets dedup tracking
        hb2 = {"pid": 5678, "instance_id": "inst-2", "phase": "running", "loop": 200.0, "frame": 200.0}
        evaluate_recovery_step(
            hb=hb2,
            pid=5678,
            now_mono=240.0,
            enable_kill=False,
            limiter=limiter,
            mqtt=mqtt,
            reported=reported,
            last_instance_id=last_id,
            wall_time=240.0,
        )
        self.assertEqual(mqtt.publish_json.call_count, 2)

    def test_mqtt_client_sets_will_before_connect(self):
        from unittest.mock import patch
        from iot_gateway.mqtt_client import MqttClient

        call_order = []
        with patch("iot_gateway.mqtt_client.mqtt.Client") as mock_cls:
            mock_cli = MagicMock()
            mock_cli.will_set.side_effect = lambda *a, **kw: call_order.append(("will_set", a, kw))
            mock_cls.return_value = mock_cli
            c = MqttClient(
                host="127.0.0.1",
                port=1883,
                client_id="test-will",
                will=("edgesentinel/system/health", {"monitor": "offline", "ai_engine": "unknown"}),
            )
            def _fake_connect(*a, **kw):
                call_order.append(("connect", a, kw))
                c._connected_event.set()
            mock_cli.connect.side_effect = _fake_connect
            c.connect(timeout=0.1, blocking=False)

        self.assertEqual([name for name, _, _ in call_order[:2]], ["will_set", "connect"])
        _, args, kwargs = call_order[0]
        self.assertEqual(args[0], "edgesentinel/system/health")
        self.assertEqual(kwargs.get("qos"), 1)
        self.assertEqual(kwargs.get("retain"), True)

    def test_recovery_same_instance_does_not_reconsume_limiter_and_reports_kill_failed(self):
        from recovery_manager.main import evaluate_recovery_step

        mqtt = MagicMock()
        limiter = RestartLimiter(3, 600)
        reported = set()
        kill_times = {}
        hb = {"pid": 1234, "instance_id": "inst-stuck", "phase": "running", "loop": 0.0, "frame": 0.0}
        last_id = None
        for t in range(40, 85, 5):
            last_id = evaluate_recovery_step(
                hb=hb,
                pid=1234,
                now_mono=float(t),
                enable_kill=True,
                limiter=limiter,
                mqtt=mqtt,
                reported=reported,
                last_instance_id=last_id,
                kill_fn=lambda pid, sig: None,
                wall_time=float(t),
                kill_times=kill_times,
            )
        actions = [call.args[1]["action"] for call in mqtt.publish_json.call_args_list]
        self.assertEqual(len(limiter._history), 1)
        self.assertEqual(actions, ["kill_for_restart", "kill_failed"])

    def test_publisher_poll_does_not_retry_unmarked(self):
        from event_manager.publisher import EventPublisher

        repo = MagicMock()
        repo.mark_published.return_value = False
        mqtt = MagicMock()
        pub = EventPublisher(mqtt, repo, "edgesentinel/ai/event", "orangepi-01")
        for i in range(50):
            pub._acked_unmarked[f"e-{i}"] = None
        for _ in range(13):
            pub.poll()
        self.assertEqual(repo.mark_published.call_count, 0)

    def test_diagnostics_aggregate_health_does_not_trigger_stalled(self):
        from system_monitor.diagnostics import aggregate_health

        ok_npu = {"status": "ok"}
        ok_cam = {"status": "ok"}
        ok_mqtt = {"status": "ok"}
        self.assertEqual(aggregate_health("ok", 40.0, ok_npu, ok_cam, ok_mqtt), "ok")
        self.assertEqual(aggregate_health("ok", 40.0, {"status": "unknown"}, ok_cam, ok_mqtt), "ok")
        self.assertEqual(aggregate_health("ok", 40.0, {"status": "error"}, ok_cam, ok_mqtt), "degraded")
        self.assertEqual(aggregate_health("ok", 40.0, ok_npu, {"status": "missing"}, ok_mqtt), "degraded")
        self.assertEqual(aggregate_health("ok", 95.0, ok_npu, ok_cam, ok_mqtt), "degraded")
        self.assertEqual(aggregate_health("ok", 40.0, ok_npu, ok_cam, {"status": "disconnected"}), "degraded")
        self.assertEqual(aggregate_health("stalled", 40.0, ok_npu, ok_cam, ok_mqtt), "stalled")
        self.assertEqual(aggregate_health("starting", 40.0, ok_npu, ok_cam, ok_mqtt), "starting")

    def test_check_camera_and_npu_diagnostics(self):
        import subprocess
        from system_monitor.diagnostics import check_camera, check_npu

        dev_root = self.root / "dev"
        sysfs_root = self.root / "sysfs"
        dev_root.mkdir()
        (sysfs_root / "video0").mkdir(parents=True)
        (sysfs_root / "video0" / "name").write_text("TEST CAM\n", encoding="utf-8")

        # Missing /dev/video0
        c_missing = check_camera(0, {"phase": "running", "frame": 100.0}, 105.0, dev_root=dev_root, sysfs_root=sysfs_root)
        self.assertEqual(c_missing["status"], "missing")
        self.assertFalse(c_missing["present"])

        # Present /dev/video0 with fresh vs stale frame
        (dev_root / "video0").write_text("", encoding="utf-8")
        c_ok = check_camera(0, {"phase": "running", "frame": 100.0}, 105.0, dev_root=dev_root, sysfs_root=sysfs_root)
        self.assertEqual(c_ok["status"], "ok")
        self.assertEqual(c_ok["name"], "TEST CAM")
        c_stale = check_camera(0, {"phase": "running", "frame": 50.0}, 105.0, dev_root=dev_root, sysfs_root=sysfs_root)
        self.assertEqual(c_stale["status"], "degraded")

        # NPU device present + CLI ok vs CLI fail
        fake_npu = self.root / "dxrt0"
        fake_npu.write_text("", encoding="utf-8")
        ok_proc = subprocess.CompletedProcess(["dxcli", "-s"], 0, stdout="* Device 0: M1\n", stderr="")
        bad_proc = subprocess.CompletedProcess(["dxcli", "-s"], 1, stdout="", stderr="err")
        self.assertEqual(check_npu(fake_npu, cli_runner=lambda cmd: ok_proc)["status"], "ok")
        self.assertEqual(check_npu(fake_npu, cli_runner=lambda cmd: bad_proc)["status"], "error")

    def test_gateway_status_payload_and_lwt(self):
        from iot_gateway.status import GATEWAY_WILL_PAYLOAD, build_gateway_status

        repo = EventRepository(self.root / "t.db")
        spool_dir = self.root / "spool"
        spool_dir.mkdir()
        (spool_dir / "pending1.json").write_text("{}", encoding="utf-8")
        repo.save(EVENT)

        s1 = build_gateway_status(repo, spool_dir, True, "2026-12-17T14:25:00+09:00")
        self.assertEqual(s1["status"], "online")
        self.assertTrue(s1["broker_connected"])
        self.assertEqual(s1["unpublished_count"], 1)
        self.assertEqual(s1["spool_count"], 1)
        self.assertIsNone(s1["last_published_at"])

        repo.mark_published(EVENT.event_id)
        s2 = build_gateway_status(repo, spool_dir, True, "2026-12-17T14:25:05+09:00")
        self.assertEqual(s2["unpublished_count"], 0)
        self.assertIsNotNone(s2["last_published_at"])
        self.assertIn("+09:00", s2["last_published_at"])
        self.assertEqual(GATEWAY_WILL_PAYLOAD, {"status": "offline", "broker_connected": False})

    def test_npu_checker_caches_cli_for_60s_and_invalidates_on_failure(self):
        import subprocess
        from system_monitor.diagnostics import NpuChecker

        fake_npu = self.root / "dxrt0"
        fake_npu.write_text("", encoding="utf-8")
        now = 0.0
        calls = []

        def ok_runner(cmd):
            calls.append(now)
            return subprocess.CompletedProcess(cmd, 0, stdout="* Device 0: M1\n", stderr="")

        checker = NpuChecker(fake_npu, cli_interval_sec=60.0, cli_runner=ok_runner, clock=lambda: now)
        for now in (0.0, 10.0, 30.0, 59.0):
            res = checker.check()
            self.assertEqual(res["status"], "ok")
        self.assertEqual(len(calls), 1)

        now = 60.0
        self.assertEqual(checker.check()["status"], "ok")
        self.assertEqual(len(calls), 2)

        # CLI failure must drop cache so next call retries immediately
        def fail_runner(cmd):
            calls.append(now)
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="err")

        checker._cli_runner = fail_runner
        now = 120.0
        self.assertEqual(checker.check()["status"], "error")
        self.assertEqual(len(calls), 3)
        now = 125.0
        self.assertEqual(checker.check()["status"], "error")
        self.assertEqual(len(calls), 4)

        # Missing CLI -> unknown (not error) when device node exists
        no_cli = NpuChecker(fake_npu, cli_interval_sec=60.0, clock=lambda: 0.0, which_fn=lambda _: None)
        res_unknown = no_cli.check()
        self.assertEqual(res_unknown["status"], "unknown")
        self.assertEqual(res_unknown["detail"], "cli not found")

    def test_utc_sqlite_to_kst_iso(self):
        from iot_gateway.status import utc_sqlite_to_kst_iso

        self.assertEqual(utc_sqlite_to_kst_iso("2026-12-17 05:30:07"), "2026-12-17T14:30:07+09:00")
        self.assertIsNone(utc_sqlite_to_kst_iso(None))

if __name__ == "__main__":
    unittest.main()
