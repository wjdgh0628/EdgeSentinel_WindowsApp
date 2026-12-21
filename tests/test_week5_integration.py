"""End-to-end integration tests for Week 5 (no hardware or external broker required)."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from database.db import init_db
from database.event_repository import EventRepository
from event_manager.event_manager import EventManager
from event_manager.snapshot_manager import SnapshotManager
from iot_gateway.main import SensorInboxProcessor
from iot_gateway.sensors import SensorIngestor
from iot_gateway.shm import write_json_atomic
from iot_gateway.uplink import UplinkBridge
from system_monitor.retention import cleanup_snapshots
from system_monitor.system_status import ServiceChecker

KST = timezone(timedelta(hours=9))


class FakeUplinkMqtt:
    """Controllable fake MQTT client for UplinkBridge integration testing."""

    def __init__(self, connected: bool = False):
        self.is_connected = connected
        self.published = []  # list of (topic, payload, info)

    def publish_tracked(self, topic: str, payload: dict):
        if not self.is_connected:
            return None
        info = MagicMock()
        info._acked = False
        info.is_published.side_effect = lambda: info._acked
        self.published.append((topic, payload, info))
        return info

    def ensure_connected(self, timeout: float = 2.0):
        return self.is_connected

    def ack_all(self):
        for _, _, info in self.published:
            info._acked = True


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestWeek5Integration(unittest.TestCase):
    def setUp(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.snap_dir = self.root / "data" / "events"
        self.shm_dir = self.root / "shm"
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)

        self.repo = EventRepository(self.db_path)
        self.now_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=KST)
        self.now_mono = 100.0

        self.settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            busy_timeout_sec=5.0,
            device_id="orangepi-01",
            sensors_stale_sec=90.0,
            shm_dir=self.shm_dir,
            status_stale_sec=30.0,
            max_page_size=200,
        )
        self.fake_checker = MagicMock(spec=ServiceChecker)
        self.fake_checker.check.return_value = {
            "edgesentinel-ai": "active",
            "edgesentinel-monitor": "active",
            "edgesentinel-recovery": "active",
            "edgesentinel-gateway": "active",
            "edgesentinel-backend": "active",
        }
        self.app = create_app(
            self.settings,
            service_checker=self.fake_checker,
            clock=lambda: self.now_dt,
        )
        self.client = TestClient(self.app)
        self.sensor_cfg = {
            "enabled": True,
            "topic": "edgesentinel/sensor/+/data",
            "stale_sec": 60,
            "retention_days": 30,
            "max_clock_skew_sec": 300,
            "allowed_types": {
                "temperature": {"unit": "C", "min": -40, "max": 125},
                "humidity": {"unit": "%", "min": 0, "max": 100},
            },
            "rules": [
                {"type": "temperature", "op": ">", "value": 40, "cooldown_sec": 60},
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _write_fresh_health(self):
        ts = self.now_dt.isoformat(timespec="seconds")
        write_json_atomic(
            self.shm_dir / "health.json",
            {
                "timestamp": ts,
                "monitor": "online",
                "status": "ok",
                "ai_engine": "ok",
                "instance_id": "inst-int-1",
                "components": {
                    "npu": {"status": "ok", "device_present": True, "cli_ok": True, "detail": "DX-M1 ready"},
                    "camera": {"status": "ok", "device": "/dev/video0", "present": True, "frames_fresh": True},
                    "disk": {"status": "ok", "percent": 30.0},
                    "mqtt": {"status": "ok", "connected": True},
                },
            },
        )
        write_json_atomic(
            self.shm_dir / "gateway_status.json",
            {
                "timestamp": ts,
                "status": "online",
                "broker_connected": True,
                "unpublished_count": 0,
                "spool_count": 0,
                "last_published_at": ts,
            },
        )

    def test_scenario_1_camera_detection_to_db_api_snapshot_and_retention(self):
        from event_manager.event_filter import EventFilter

        em = EventManager(
            event_filter=EventFilter(cooldown_sec=10.0, clock=lambda: self.now_mono),
            classes=["person"],
            min_confidence=0.5,
            camera_id="cam-01",
        )
        sm = SnapshotManager(self.root, base_dir="data/events", jpeg_quality=85)
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        det = [{"class_name": "person", "confidence": 0.9, "bbox": [10, 10, 80, 100]}]

        events = em.process(det, inference_ms=45.2)
        self.assertEqual(len(events), 1)
        ev = events[0]
        ev.snapshot_path = sm.save(frame, ev.event_id, ev.captured_at)
        self.assertIsNotNone(ev.snapshot_path)
        self.assertTrue(self.repo.save(ev))

        # Before mark_published -> published == False
        r_pre = self.client.get(f"/api/events/{ev.event_id}")
        self.assertEqual(r_pre.status_code, 200)
        self.assertFalse(r_pre.json()["published"])
        self.assertTrue(r_pre.json()["snapshot_available"])

        # After mark_published -> published == True
        self.assertTrue(self.repo.mark_published(ev.event_id))
        r_post = self.client.get(f"/api/events/{ev.event_id}")
        self.assertTrue(r_post.json()["published"])

        # Filtered list & JPEG snapshot
        r_list = self.client.get("/api/events", params={"event_type": "person_detected"})
        self.assertEqual(len(r_list.json()["items"]), 1)
        r_snap = self.client.get(f"/api/events/{ev.event_id}/snapshot")
        self.assertEqual(r_snap.status_code, 200)
        self.assertEqual(r_snap.headers["content-type"], "image/jpeg")
        self.assertTrue(r_snap.content.startswith(b"\xff\xd8\xff"))

        # Same detection within cooldown -> no additional event
        self.now_mono += 3.0
        self.assertEqual(em.process(det, inference_ms=44.0), [])
        self.assertEqual(len(self.client.get("/api/events").json()["items"]), 1)

        # Age snapshot file and run retention -> snapshot 404, event row preserved
        abs_snap = self.root / ev.snapshot_path
        old_epoch = (self.now_dt - timedelta(days=10)).timestamp()
        os.utime(abs_snap, (old_epoch, old_epoch))
        removed = cleanup_snapshots(self.root, "data/events", max_age_days=7, max_total_mb=2000, repo=self.repo)
        self.assertEqual(len(removed), 1)
        self.assertEqual(self.client.get(f"/api/events/{ev.event_id}/snapshot").status_code, 404)
        self.assertEqual(self.client.get(f"/api/events/{ev.event_id}").status_code, 200)
        self.assertFalse(self.client.get(f"/api/events/{ev.event_id}").json()["snapshot_available"])

    def test_scenario_2_sensor_ingest_alert_stale_dedup_and_stats(self):
        self._write_fresh_health()
        ing = SensorIngestor(
            self.repo,
            self.sensor_cfg,
            clock=lambda: self.now_mono,
            wall_clock=lambda: self.now_dt,
        )
        proc = SensorInboxProcessor(
            self.repo,
            ing,
            clock=lambda: self.now_mono,
            wall_clock=lambda: self.now_dt,
        )

        # 3 normal + 2 spike readings (within cooldown)
        vals = [22.0, 23.0, 24.0, 42.0, 44.0]
        last_payload = ""
        for idx, v in enumerate(vals):
            self.now_dt = self.now_dt + timedelta(seconds=1)
            self.now_mono += 1.0
            last_payload = json.dumps({
                "schema_version": 1,
                "sensor_id": "env-01",
                "type": "temperature",
                "value": v,
                "unit": "C",
                "ts": self.now_dt.isoformat(timespec="milliseconds"),
            })
            proc.on_message("edgesentinel/sensor/env-01/data", last_payload)

        proc.drain()
        self.assertEqual(len(self.repo.readings("env-01")), 5)
        self.assertEqual(ing.alerts_created, 1)

        r_sen_ev = self.client.get("/api/events", params={"source": "sensor"})
        self.assertEqual(len(r_sen_ev.json()["items"]), 1)

        # Write sensors.json -> /api/sensors shows latest 44.0, stale=False
        write_json_atomic(
            self.shm_dir / "sensors.json",
            ing.snapshot_status(received=proc.received, queue_dropped=proc.queue_dropped, inbox_backlog=self.repo.inbox_count()),
        )
        r_s1 = self.client.get("/api/sensors")
        self.assertEqual(len(r_s1.json()["items"]), 1)
        self.assertAlmostEqual(r_s1.json()["items"][0]["value"], 44.0)
        self.assertFalse(r_s1.json()["items"][0]["stale"])

        # Advance clock beyond stale_sec (60s) -> stale=True & sensors_stale warning
        self.now_mono += 65.0
        self.now_dt = self.now_dt + timedelta(seconds=65)
        self._write_fresh_health()
        write_json_atomic(
            self.shm_dir / "sensors.json",
            ing.snapshot_status(received=proc.received, queue_dropped=proc.queue_dropped, inbox_backlog=self.repo.inbox_count()),
        )
        self.assertTrue(self.client.get("/api/sensors").json()["items"][0]["stale"])
        st_resp = self.client.get("/api/status").json()
        self.assertIn("sensors_stale", st_resp["warnings"])
        self.assertEqual(st_resp["overall"], "ok")

        # Resend duplicate payload -> duplicate++, readings count unchanged
        proc.on_message("edgesentinel/sensor/env-01/data", last_payload)
        proc.drain()
        self.assertEqual(ing.duplicate, 1)
        self.assertEqual(len(self.repo.readings("env-01")), 5)

        # /api/stats -> sensor_alerts==1, readings_count==5
        stats = self.client.get("/api/stats", params={"date": "2026-12-21"}).json()
        self.assertEqual(stats["sensor_alerts"], 1)
        self.assertEqual(stats["readings_count"], 5)

    def test_scenario_3_uplink_disconnect_and_recovery(self):
        from database.models import Event

        self._write_fresh_health()
        fake_mqtt = FakeUplinkMqtt(connected=False)
        bridge = UplinkBridge(
            mqtt_client=fake_mqtt,
            repository=self.repo,
            topic_prefix="edgesentinel/{device_id}",
            device_id="orangepi-01",
            clock=lambda: self.now_mono,
        )

        # Save 3 events while disconnected
        eids = ["up-1", "up-2", "up-3"]
        for idx, eid in enumerate(eids, start=1):
            self.repo.save(
                Event(
                    event_id=eid,
                    event_type="person_detected",
                    class_name="person",
                    confidence=0.85,
                    bbox=[0, 0, 10, 10],
                    camera_id="cam-01",
                    captured_at=f"2026-12-21T10:00:0{idx}.000+09:00",
                    inference_ms=40.0,
                    snapshot_path=None,
                    status="new",
                    source="camera",
                )
            )

        for _ in range(3):
            self.now_mono += 1.0
            bridge.step()
        self.assertEqual(len(fake_mqtt.published), 0)

        write_json_atomic(
            self.shm_dir / "uplink.json",
            {"timestamp": self.now_dt.isoformat(timespec="seconds"), **bridge.status()},
        )
        st_down = self.client.get("/api/status").json()
        self.assertEqual(st_down["components"]["uplink"]["status"], "disconnected")
        self.assertEqual(st_down["components"]["uplink"]["backlog"], 3)
        self.assertIn("uplink_disconnected", st_down["warnings"])
        self.assertEqual(st_down["overall"], "ok")

        # Reconnect -> 3 events published in order -> PUBACK -> backlog 0, no duplicates
        fake_mqtt.is_connected = True
        self.now_mono += 1.0
        bridge.step()
        self.assertEqual([p[1]["event_id"] for p in fake_mqtt.published], eids)
        fake_mqtt.ack_all()
        self.now_mono += 1.0
        bridge.step()
        self.assertEqual(len(fake_mqtt.published), 3)
        self.assertEqual(bridge.status()["uplink_backlog"], 0)
        for eid in eids:
            self.assertTrue(self.client.get(f"/api/events/{eid}").json()["uplinked"])

    def test_scenario_4_status_source_failures(self):
        # 1) health.json missing -> overall=unknown
        st1 = self.client.get("/api/status").json()
        self.assertEqual(st1["overall"], "unknown")

        # 2) system_status.json stale + fresh source files -> served_from=sources + monitor_not_writing
        self._write_fresh_health()
        old_ts = (self.now_dt - timedelta(seconds=60)).isoformat(timespec="seconds")
        write_json_atomic(self.shm_dir / "system_status.json", {"timestamp": old_ts, "overall": "ok"})
        st2 = self.client.get("/api/status").json()
        self.assertEqual(st2["served_from"], "sources")
        self.assertIn("monitor_not_writing", st2["warnings"])
        self.assertEqual(st2["overall"], "ok")

        # 3) Corrupt sensors.json -> no exception, sensors unknown
        (self.shm_dir / "sensors.json").write_text("{corrupt", encoding="utf-8")
        st3 = self.client.get("/api/status").json()
        self.assertEqual(st3["components"]["sensors"]["status"], "unknown")

    def test_scenario_5_restart_preserves_inbox_sensors_and_uplink_state(self):
        from database.models import Event

        # Leave 2 unprocessed rows in sensor_inbox
        for i in (1, 2):
            ts = (self.now_dt + timedelta(seconds=i)).isoformat(timespec="milliseconds")
            payload = json.dumps({
                "schema_version": 1,
                "sensor_id": f"env-r{i}",
                "type": "temperature",
                "value": 20.0 + i,
                "unit": "C",
                "ts": ts,
            })
            self.assertTrue(self.repo.inbox_put(f"edgesentinel/sensor/env-r{i}/data", payload, ts))

        # Recreate ingestor & processor (simulating process restart)
        ing2 = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc2 = SensorInboxProcessor(self.repo, ing2, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc2.drain()
        self.assertEqual(self.repo.inbox_count(), 0)
        self.assertEqual(len(self.repo.latest_readings()), 2)

        # Recreate ingestor again -> restores both sensors from DB
        ing3 = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(sorted(ing3.snapshot_status()["sensors"].keys()), ["env-r1", "env-r2"])

        # Uplink restart: 1 already uplinked, 1 pending -> new bridge only sends pending
        for eid in ("u-done", "u-pend"):
            self.repo.save(
                Event(
                    event_id=eid, event_type="person_detected", class_name="person",
                    confidence=0.9, bbox=[0, 0, 10, 10], camera_id="cam-01",
                    captured_at=f"2026-12-21T10:01:0{'1' if eid == 'u-done' else '2'}.000+09:00",
                    inference_ms=40.0, snapshot_path=None, status="new", source="camera",
                )
            )
        self.repo.mark_uplinked("u-done")

        fake_mqtt = FakeUplinkMqtt(connected=True)
        bridge2 = UplinkBridge(fake_mqtt, self.repo, "edgesentinel/{device_id}", "orangepi-01", clock=lambda: self.now_mono)
        bridge2.step()
        self.assertEqual([p[1]["event_id"] for p in fake_mqtt.published], ["u-pend"])


if __name__ == "__main__":
    unittest.main()
