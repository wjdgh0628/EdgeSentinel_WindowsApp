"""End-to-end integration tests for Week 6 (no hardware or external broker required)."""

import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from database.event_repository import EventRepository
from database.models import Event
from database.sensor_rules import extract_rule_keys
from iot_gateway.main import SensorInboxProcessor
from iot_gateway.sensors import SensorIngestor
from iot_gateway.shm import write_json_atomic
from iot_gateway.uplink import UplinkBridge
from scripts.backup_db import backup_database
from system_monitor.retention import remove_snapshot_files
from system_monitor.system_status import ServiceChecker, build_system_status
from tests.test_week5_integration import FakeUplinkMqtt

KST = timezone(timedelta(hours=9))


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestWeek6Integration(unittest.TestCase):
    def setUp(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.shm_dir = self.root / "shm"
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        self.repo = EventRepository(self.db_path)

        self.now_mono = 1000.0
        self.now_dt = datetime(2026, 12, 21, 15, 0, 0, tzinfo=KST)
        self.sensor_cfg = {
            "topic": "edgesentinel/sensor/+/data",
            "stale_sec": 60,
            "retention_days": 30,
            "max_clock_skew_sec": 300,
            "allowed_types": {
                "temperature": {"unit": "C", "min": -40, "max": 125},
                "humidity": {"unit": "%", "min": 0, "max": 100},
            },
            "rules": [
                {"type": "temperature", "op": ">", "value": 40.0, "hysteresis": 1.0, "cooldown_sec": 60, "repeat_sec": 0},
            ],
        }
        self.checker = MagicMock(spec=ServiceChecker)
        self.checker.check.return_value = {
            "edgesentinel-ai": "active",
            "edgesentinel-monitor": "active",
            "edgesentinel-recovery": "active",
            "edgesentinel-gateway": "active",
            "edgesentinel-backend": "active",
        }
        self.settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            shm_dir=self.shm_dir,
            sensor_rule_keys=extract_rule_keys(self.sensor_cfg["rules"]),
            uplink_max_backlog_age_hours=72.0,
        )
        self.app = create_app(self.settings, service_checker=self.checker, clock=lambda: self.now_dt)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def _push_reading(self, proc: SensorInboxProcessor, sid: str, value: float, dt: datetime):
        payload = json.dumps({
            "schema_version": 1,
            "sensor_id": sid,
            "type": "temperature",
            "value": value,
            "unit": "C",
            "ts": dt.isoformat(timespec="milliseconds"),
        })
        proc.on_message(f"edgesentinel/sensor/{sid}/data", payload)

    def _health_src(self):
        return {
            "timestamp": self.now_dt.isoformat(timespec="seconds"),
            "monitor": "online",
            "status": "ok",
            "ai_engine": "ok",
            "instance_id": "inst-w6",
            "components": {
                "npu": {"status": "ok"},
                "camera": {"status": "ok"},
                "disk": {"status": "ok", "percent": 32.0},
                "storage": {"db_size_mb": 1.2, "db_warn_mb": 1024.0, "last_cleanup": None},
                "mqtt": {"status": "ok", "connected": True},
            },
        }

    def test_01_sensor_alert_full_lifecycle_uplink_status_and_api(self):
        ing = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc = SensorInboxProcessor(self.repo, ing)
        up_mqtt = FakeUplinkMqtt(connected=True)
        bridge = UplinkBridge(
            mqtt_client=up_mqtt,
            repository=self.repo,
            topic_prefix="edgesentinel/{device_id}",
            device_id="orangepi-01",
            clock=lambda: self.now_mono,
            max_backlog_age_hours=72.0,
            wall_clock=lambda: self.now_dt,
        )

        # Normal 3 readings
        for _ in range(3):
            self.now_dt += timedelta(seconds=1)
            self.now_mono += 1.0
            self._push_reading(proc, "env-i1", 24.0, self.now_dt)
        proc.drain()

        # Breach 5 readings (>40) + hysteresis 2 readings (39.5)
        for val in (43.0, 44.0, 45.0, 46.0, 47.0, 39.5, 39.5):
            self.now_dt += timedelta(seconds=1)
            self.now_mono += 1.0
            self._push_reading(proc, "env-i1", val, self.now_dt)
        proc.drain()

        # Midpoint check: active alert warning + API alert_state="alert"
        sen_snap_mid = ing.snapshot_status()
        st_mid = build_system_status(
            sources={"health": self._health_src(), "gateway_status": None, "uplink": None, "sensors": sen_snap_mid},
            services=self.checker.check(),
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertIn("sensor_alert_active:env-i1", st_mid["warnings"])
        self.assertEqual(st_mid["overall"], "ok")
        sensors_mid = self.client.get("/api/sensors").json()["items"]
        self.assertEqual(sensors_mid[0]["alert_state"]["state"], "alert")

        # Forward alert via uplink
        bridge.step()
        up_mqtt.ack_all()
        bridge.poll()

        # Clear with 2 normal readings (<=39.0)
        for _ in range(2):
            self.now_dt += timedelta(seconds=1)
            self.now_mono += 1.0
            self._push_reading(proc, "env-i1", 25.0, self.now_dt)
        proc.drain()

        # Forward cleared via uplink
        bridge.step()
        up_mqtt.ack_all()
        bridge.poll()
        # Extra step must send 0 duplicates
        bridge.step()

        # Verify events via API
        ev_items = self.client.get("/api/events?source=sensor").json()["items"]
        self.assertEqual(len(ev_items), 2)
        cleared_ev, alert_ev = ev_items[0], ev_items[1]
        self.assertEqual(alert_ev["event_type"], "sensor_alert")
        self.assertEqual(cleared_ev["event_type"], "sensor_alert_cleared")
        self.assertEqual(cleared_ev["details"]["alert_event_id"], alert_ev["event_id"])
        self.assertEqual(alert_ev["details"]["value"], 43.0)

        # Verify uplink received both with 0 duplicates
        up_ids = [p["event_id"] for _, p, _ in up_mqtt.published]
        self.assertEqual(len(up_ids), 2)
        self.assertEqual(set(up_ids), {alert_ev["event_id"], cleared_ev["event_id"]})

        # Post-clear warning gone & alert_state="normal"
        sen_snap_end = ing.snapshot_status()
        st_end = build_system_status(
            sources={"health": self._health_src(), "gateway_status": None, "uplink": None, "sensors": sen_snap_end},
            services=self.checker.check(),
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertNotIn("sensor_alert_active:env-i1", st_end["warnings"])
        sensors_end = self.client.get("/api/sensors").json()["items"]
        self.assertEqual(sensors_end[0]["alert_state"]["state"], "normal")

    def test_02_alert_state_persists_across_gateway_restart(self):
        ing1 = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc1 = SensorInboxProcessor(self.repo, ing1)
        self._push_reading(proc1, "env-i2", 45.0, self.now_dt)
        proc1.drain()
        self.assertEqual(len(self.repo.recent(limit=10)), 1)

        # Simulate gateway restart (brand-new ingestor, processor, uplink bridge)
        ing2 = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc2 = SensorInboxProcessor(self.repo, ing2)
        for _ in range(3):
            self.now_dt += timedelta(seconds=2)
            self.now_mono += 2.0
            self._push_reading(proc2, "env-i2", 46.0, self.now_dt)
        proc2.drain()
        # Still only 1 alert
        self.assertEqual(len(self.repo.recent(limit=10)), 1)

        # Normal reading -> 1 cleared event
        self.now_dt += timedelta(seconds=2)
        self.now_mono += 2.0
        self._push_reading(proc2, "env-i2", 24.0, self.now_dt)
        proc2.drain()
        evs = self.repo.recent(limit=10)
        self.assertEqual([e.event_type for e in evs], ["sensor_alert_cleared", "sensor_alert"])

    def test_03_retention_cleanup_preserves_open_alert_and_api_consistency(self):
        # 100d old open alert
        old_dt = self.now_dt - timedelta(days=100)
        ing = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: 10.0, wall_clock=lambda: old_dt)
        proc = SensorInboxProcessor(self.repo, ing)
        self._push_reading(proc, "env-old", 48.0, old_dt)
        proc.drain()
        open_alert_id = self.repo.recent(limit=5)[0].event_id

        # 100d old camera event with snapshot + 10d old + today
        snap_rel = "data/events/2026-09-12/old.jpg"
        snap_file = self.root / snap_rel
        snap_file.parent.mkdir(parents=True, exist_ok=True)
        snap_file.write_bytes(b"fake-jpg")

        for eid, dt, sp in (
            ("ev-100d", old_dt + timedelta(seconds=5), snap_rel),
            ("ev-10d", self.now_dt - timedelta(days=10), None),
            ("ev-today", self.now_dt - timedelta(minutes=5), None),
        ):
            self.repo.save(
                Event(
                    event_id=eid,
                    event_type="person_detected",
                    class_name="person",
                    confidence=0.9,
                    bbox=[0, 0, 10, 10],
                    camera_id="cam-01",
                    captured_at=dt.isoformat(timespec="milliseconds"),
                    inference_ms=50.0,
                    snapshot_path=sp,
                )
            )

        cutoff = (self.now_dt - timedelta(days=30)).isoformat(timespec="milliseconds")
        res = self.repo.delete_events_before(cutoff)
        removed = remove_snapshot_files(self.root, res["snapshot_paths"])
        self.assertEqual(res["deleted"], 1)
        self.assertEqual(removed, 1)
        self.assertFalse(snap_file.exists())

        # Cursor pagination over remaining 3 events (ev-today, ev-10d, open_alert_id)
        p1 = self.client.get("/api/events?limit=2").json()
        self.assertEqual(len(p1["items"]), 2)
        self.assertIsNotNone(p1["next_before"])
        p2 = self.client.get(f"/api/events?limit=2&before={p1['next_before']}").json()
        self.assertEqual(len(p2["items"]), 1)
        seen_ids = {x["event_id"] for x in p1["items"] + p2["items"]}
        self.assertEqual(seen_ids, {"ev-today", "ev-10d", open_alert_id})

        stats = self.client.get("/api/stats").json()
        self.assertEqual(stats["events_by_class"].get("person"), 1)  # ev-today only for today's range

    def test_04_uplink_age_limit_filters_expired_and_emits_warning(self):
        old_ev = Event(
            event_id="ev-100h",
            event_type="person_detected",
            class_name="person",
            confidence=0.9,
            bbox=[0, 0, 10, 10],
            camera_id="cam-01",
            captured_at=(self.now_dt - timedelta(hours=100)).isoformat(timespec="milliseconds"),
            inference_ms=50.0,
        )
        fresh_ev = Event(
            event_id="ev-1h",
            event_type="person_detected",
            class_name="person",
            confidence=0.9,
            bbox=[0, 0, 10, 10],
            camera_id="cam-01",
            captured_at=(self.now_dt - timedelta(hours=1)).isoformat(timespec="milliseconds"),
            inference_ms=50.0,
        )
        self.repo.save(old_ev)
        self.repo.save(fresh_ev)

        up_mqtt = FakeUplinkMqtt(connected=True)
        bridge = UplinkBridge(
            mqtt_client=up_mqtt,
            repository=self.repo,
            topic_prefix="edgesentinel/{device_id}",
            device_id="orangepi-01",
            clock=lambda: self.now_mono,
            max_backlog_age_hours=72.0,
            wall_clock=lambda: self.now_dt,
        )
        bridge.step()
        up_mqtt.ack_all()
        bridge.poll()

        sent_ids = [p["event_id"] for _, p, _ in up_mqtt.published]
        self.assertEqual(sent_ids, ["ev-1h"])

        up_status = {"timestamp": self.now_dt.isoformat(timespec="seconds"), **bridge.status()}
        self.assertEqual(up_status["uplink_backlog"], 0)
        self.assertEqual(up_status["expired"], 1)

        st = build_system_status(
            sources={"health": self._health_src(), "gateway_status": None, "uplink": up_status, "sensors": None},
            services=self.checker.check(),
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertIn("uplink_backlog_expired", st["warnings"])
        self.assertEqual(st["components"]["uplink"]["expired"], 1)

    def test_05_backup_file_readable_by_backend_app(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        ing = SensorIngestor(self.repo, self.sensor_cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        proc = SensorInboxProcessor(self.repo, ing)
        self._push_reading(proc, "env-bk", 44.0, self.now_dt)
        proc.drain()

        bk = backup_database(self.db_path, self.root / "backups", keep=3, now_dt=self.now_dt)
        bk_settings = BackendSettings(
            root=self.root,
            db_path=Path(bk["path"]),
            snapshot_dir=Path("data/events"),
            shm_dir=self.shm_dir,
            sensor_rule_keys=extract_rule_keys(self.sensor_cfg["rules"]),
        )
        bk_client = TestClient(create_app(bk_settings, service_checker=self.checker, clock=lambda: self.now_dt))
        ev_resp = bk_client.get("/api/events?source=sensor")
        self.assertEqual(ev_resp.status_code, 200)
        self.assertEqual(len(ev_resp.json()["items"]), 1)
        sen_resp = bk_client.get("/api/sensors")
        self.assertEqual(sen_resp.status_code, 200)
        self.assertEqual(sen_resp.json()["items"][0]["sensor_id"], "env-bk")

    def test_06_gateway_config_check_rejects_bad_and_allows_good(self):
        from iot_gateway import main as gw_main

        root = Path(__file__).resolve().parents[1]
        base_cfg = yaml.safe_load((root / "config" / "config.yaml").read_text(encoding="utf-8"))

        bad_cfg = dict(base_cfg)
        bad_cfg["sensors"] = dict(base_cfg["sensors"])
        bad_cfg["sensors"]["rules"] = [{"type": "temperature", "op": "==", "value": 40}]
        bad_path = self.root / "bad.yaml"
        bad_path.write_text(yaml.safe_dump(bad_cfg), encoding="utf-8")
        self.assertEqual(gw_main.main(config_path=bad_path), 2)

        # Valid config passes validation and proceeds to initialize EventRepository
        good_cfg = dict(base_cfg)
        good_cfg["storage"] = dict(base_cfg["storage"], db_path=str(self.root / "gw_ok.db"))
        good_cfg["sensors"] = dict(base_cfg["sensors"], enabled=False)
        good_cfg["uplink"] = dict(base_cfg["uplink"], enabled=False)
        good_path = self.root / "good.yaml"
        good_path.write_text(yaml.safe_dump(good_cfg), encoding="utf-8")

        # Stop immediately on first sleep inside main loop
        with patch.object(gw_main.time, "sleep", side_effect=KeyboardInterrupt):
            try:
                gw_main.main(config_path=good_path)
            except KeyboardInterrupt:
                pass
        self.assertTrue((self.root / "gw_ok.db").is_file())


if __name__ == "__main__":
    unittest.main()
