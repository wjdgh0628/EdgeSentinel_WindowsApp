import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from database.db import init_db, migrate
from database.event_repository import EventRepository
from database.models import Event
from iot_gateway.sensors import SensorIngestor
from system_monitor.system_status import ServiceChecker, build_system_status

KST = timezone(timedelta(hours=9))


class TestWeek6Day1StatefulAlerts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.repo = EventRepository(self.db_path)
        self.now_mono = 100.0
        self.now_dt = datetime(2026, 12, 22, 10, 0, 0, tzinfo=KST)
        self.cfg = {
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
                {"type": "temperature", "op": ">", "value": 40, "hysteresis": 1.0, "cooldown_sec": 60, "repeat_sec": 0},
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def _send(self, ing, val, dt=None, sid="env-01", stype="temperature", unit="C"):
        t = dt if dt is not None else self.now_dt
        payload = json.dumps({
            "schema_version": 1,
            "sensor_id": sid,
            "type": stype,
            "value": val,
            "unit": unit,
            "ts": t.isoformat(timespec="milliseconds"),
        })
        return ing.handle_message(f"edgesentinel/sensor/{sid}/data", payload, received_at=t.isoformat(timespec="milliseconds"))

    def test_1_single_alert_on_breach_and_zero_while_sustained(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        r0 = self._send(ing, 43.0)
        self.assertEqual(len(r0["alerts"]), 1)
        self.assertEqual(r0["alerts"][0].event_type, "sensor_alert")
        self.assertEqual(r0["alerts"][0].details["value"], 43.0)
        self.assertFalse(r0["alerts"][0].details["reminder"])

        for i in range(1, 11):
            self.now_dt += timedelta(seconds=15)
            self.now_mono += 15.0
            r = self._send(ing, 43.0 + i * 0.1)
            self.assertEqual(r["alerts"], [])
        self.assertEqual(ing.alerts_created, 1)

    def test_2_hysteresis_prevents_early_clear_then_clears_at_bound(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        r_open = self._send(ing, 43.0)
        alert_id = r_open["alerts"][0].event_id
        alert_since = r_open["alerts"][0].details["measured_at"]

        # 39.5 is in hysteresis band (40 - 1 = 39.0) -> no clear
        self.now_dt += timedelta(seconds=30)
        self.assertEqual(self._send(ing, 39.5)["alerts"], [])

        # 39.0 <= 39.0 -> cleared with duration_sec=60.0 and alert_event_id
        self.now_dt += timedelta(seconds=30)
        r_clr = self._send(ing, 39.0)
        self.assertEqual(len(r_clr["alerts"]), 1)
        clr = r_clr["alerts"][0]
        self.assertEqual(clr.event_type, "sensor_alert_cleared")
        self.assertEqual(clr.details["state"], "normal")
        self.assertEqual(clr.details["alert_event_id"], alert_id)
        self.assertEqual(clr.details["alert_since"], alert_since)
        self.assertAlmostEqual(clr.details["duration_sec"], 60.0)
        self.assertEqual(ing.alerts_cleared, 1)

    def test_3_less_than_rule_symmetric(self):
        cfg = dict(self.cfg)
        cfg["rules"] = [{"type": "temperature", "op": "<", "value": 5.0, "hysteresis": 1.0, "cooldown_sec": 60, "repeat_sec": 0}]
        ing = SensorIngestor(self.repo, cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)

        r1 = self._send(ing, 4.0)
        self.assertEqual(len(r1["alerts"]), 1)
        self.assertEqual(r1["alerts"][0].event_type, "sensor_alert")

        # 5.5 < 5.0 + 1.0 (6.0) -> still alert
        self.now_dt += timedelta(seconds=10)
        self.assertEqual(self._send(ing, 5.5)["alerts"], [])

        # 6.0 >= 6.0 -> cleared
        self.now_dt += timedelta(seconds=10)
        r3 = self._send(ing, 6.0)
        self.assertEqual(len(r3["alerts"]), 1)
        self.assertEqual(r3["alerts"][0].event_type, "sensor_alert_cleared")

    def test_4_cooldown_suppresses_reentry_and_clear_then_allows_after(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(len(self._send(ing, 42.0)["alerts"]), 1)

        # Clear at t+10s
        self.now_dt += timedelta(seconds=10)
        self.assertEqual(self._send(ing, 38.0)["alerts"][0].event_type, "sensor_alert_cleared")

        # Re-breach at t+30s (only 20s after clear < 60s) -> suppressed=1, 0 events
        self.now_dt += timedelta(seconds=20)
        self.assertEqual(self._send(ing, 43.0)["alerts"], [])
        snap = ing.snapshot_status()
        self.assertEqual(len(snap["active_alerts"]), 1)
        self.assertTrue(snap["active_alerts"][0]["suppressed"])

        # Clear suppressed alert at t+40s -> 0 events
        self.now_dt += timedelta(seconds=10)
        self.assertEqual(self._send(ing, 38.0)["alerts"], [])

        # Breach at t+105s (65s after clear at t+40s >= 60s) -> new alert
        self.now_dt += timedelta(seconds=65)
        r_new = self._send(ing, 44.0)
        self.assertEqual(len(r_new["alerts"]), 1)
        self.assertEqual(r_new["alerts"][0].event_type, "sensor_alert")

    def test_5_restart_restores_alert_state_no_dup_and_clears(self):
        ing1 = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(len(self._send(ing1, 45.0)["alerts"]), 1)

        # Simulate restart with fresh SensorIngestor
        ing2 = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono + 5, wall_clock=lambda: self.now_dt + timedelta(seconds=5))
        self.now_dt += timedelta(seconds=10)
        self.assertEqual(self._send(ing2, 46.0)["alerts"], [])

        self.now_dt += timedelta(seconds=10)
        r_clr = self._send(ing2, 35.0)
        self.assertEqual(len(r_clr["alerts"]), 1)
        self.assertEqual(r_clr["alerts"][0].event_type, "sensor_alert_cleared")

    def test_6_late_out_of_order_reading_saved_without_state_change(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(len(self._send(ing, 45.0)["alerts"]), 1)

        # Late reading with earlier timestamp (normal value 20.0) -> stored, but must NOT clear alert
        late_dt = self.now_dt - timedelta(seconds=5)
        r_late = self._send(ing, 20.0, dt=late_dt)
        self.assertTrue(r_late["accepted"])
        self.assertEqual(r_late["alerts"], [])
        self.assertEqual(len(self.repo.readings("env-01")), 2)
        self.assertEqual(len(ing.active_alerts()), 1)

    def test_7_repeat_sec_emits_reminder(self):
        cfg = dict(self.cfg)
        cfg["rules"] = [{"type": "temperature", "op": ">", "value": 40, "hysteresis": 1.0, "cooldown_sec": 60, "repeat_sec": 120}]
        ing = SensorIngestor(self.repo, cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(len(self._send(ing, 42.0)["alerts"]), 1)

        # 100s later -> no reminder yet
        self.now_dt += timedelta(seconds=100)
        self.assertEqual(self._send(ing, 42.5)["alerts"], [])

        # 125s from open -> 1 reminder
        self.now_dt += timedelta(seconds=25)
        r_rem = self._send(ing, 43.0)
        self.assertEqual(len(r_rem["alerts"]), 1)
        self.assertTrue(r_rem["alerts"][0].details["reminder"])

    def test_8_atomic_transition_rollback_on_upsert_failure(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)

        # Drop sensor_alert_state to force UPSERT failure AFTER event INSERT inside the same transaction
        with sqlite3.connect(str(self.db_path)) as c:
            c.execute("DROP TABLE sensor_alert_state")

        r = self._send(ing, 45.0)
        self.assertEqual(r["alerts"], [])
        self.assertEqual(ing.alerts_created, 0)
        self.assertEqual(ing.active_alerts(), [])
        # Event INSERT must have rolled back too
        with sqlite3.connect(str(self.db_path)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)

    def test_9_eq_rule_rejected_with_warning(self):
        cfg = dict(self.cfg)
        cfg["rules"] = [{"type": "temperature", "op": "==", "value": 40, "cooldown_sec": 60}]
        with self.assertLogs("iot_gateway.sensors", level="WARNING") as cm:
            ing = SensorIngestor(self.repo, cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self.assertEqual(ing.rules, [])
        self.assertTrue(any("==" in m for m in cm.output))

    def test_10_migrate_legacy_db_idempotent_and_preserves_events(self):
        legacy_db = self.root / "legacy.db"
        conn = sqlite3.connect(str(legacy_db))
        conn.executescript(
            """
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, class_name TEXT NOT NULL,
                confidence REAL NOT NULL, bbox_json TEXT NOT NULL, camera_id TEXT NOT NULL,
                captured_at TEXT NOT NULL, inference_ms REAL, snapshot_path TEXT,
                status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                mqtt_published_at TEXT
            );
            INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, captured_at)
            VALUES ('old-1', 'person_detected', 'person', 0.9, '[1,2,3,4]', 'cam-01', '2026-12-20T10:00:00.000+09:00');
            """
        )
        conn.commit()
        migrate(conn)
        migrate(conn)
        conn.close()

        repo_leg = EventRepository(legacy_db)
        ev = repo_leg.get("old-1")
        self.assertIsNotNone(ev)
        self.assertIsNone(ev.details)

    def test_11_payload_details_camera_null_vs_sensor_value(self):
        cam_ev = Event("c1", "person_detected", "person", 0.9, [1, 2, 3, 4], "cam-01", "2026-12-22T10:00:00.000+09:00")
        self.assertIsNone(cam_ev.to_payload("orangepi-01")["details"])

        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        sen_ev = self._send(ing, 44.5)["alerts"][0]
        p = sen_ev.to_payload("orangepi-01")
        self.assertAlmostEqual(p["details"]["value"], 44.5)
        self.assertEqual(p["details"]["rule"]["op"], ">")

    def test_12_system_status_active_alerts_warning_without_changing_overall(self):
        ts = self.now_dt.isoformat(timespec="seconds")
        sources = {
            "health": {
                "timestamp": ts, "status": "ok", "ai_engine": "ok", "instance_id": "i1",
                "components": {"npu": {"status": "ok"}, "camera": {"status": "ok"}, "disk": {"status": "ok", "percent": 30.0}, "mqtt": {"status": "ok", "connected": True}},
            },
            "gateway_status": {"timestamp": ts, "broker_connected": True, "unpublished_count": 0, "spool_count": 0},
            "uplink": {"timestamp": ts, "uplink_enabled": False},
            "sensors": {
                "timestamp": ts,
                "sensors": {"env-01": {"type": "temperature", "value": 45.0, "unit": "C", "stale": False}},
                "active_alerts": [
                    {"sensor_id": "env-02", "type": "temperature", "rule_key": "temperature:>:40.0", "since": ts, "value": 46.0, "suppressed": False},
                    {"sensor_id": "env-01", "type": "temperature", "rule_key": "temperature:>:40.0", "since": ts, "value": 45.0, "suppressed": False},
                ],
                "stats": {},
            },
        }
        res = build_system_status(sources, None, self.now_dt, "orangepi-01")
        self.assertEqual(res["overall"], "ok")
        self.assertEqual(res["components"]["sensors"]["active_alerts"], 2)
        self.assertIn("sensor_alert_active:env-01", res["warnings"])
        self.assertIn("sensor_alert_active:env-02", res["warnings"])

    @unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
    def test_13_backend_details_alert_state_legacy_db_and_stats_cleared(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        ev_open = self._send(ing, 44.0)["alerts"][0]

        shm_dir = self.root / "shm"
        shm_dir.mkdir(exist_ok=True)
        settings = BackendSettings(root=self.root, db_path=self.db_path, snapshot_dir=Path("data/events"), shm_dir=shm_dir, sensor_rule_keys=frozenset({"temperature:>:40.0"}))
        checker = MagicMock(spec=ServiceChecker)
        checker.check.return_value = None
        client = TestClient(create_app(settings, service_checker=checker, clock=lambda: self.now_dt))

        # Event detail includes details
        r_ev = client.get(f"/api/events/{ev_open.event_id}")
        self.assertEqual(r_ev.status_code, 200)
        self.assertAlmostEqual(r_ev.json()["details"]["value"], 44.0)

        # /api/sensors includes alert_state == alert
        r_sen = client.get("/api/sensors")
        self.assertEqual(r_sen.status_code, 200)
        self.assertEqual(r_sen.json()["items"][0]["alert_state"]["state"], "alert")

        # Clear alert -> /api/stats has sensor_alerts=1 and sensor_alerts_cleared=1
        self.now_dt += timedelta(seconds=30)
        self._send(ing, 35.0)
        r_st = client.get("/api/stats", params={"date": "2026-12-22"})
        self.assertEqual(r_st.status_code, 200)
        self.assertEqual(r_st.json()["sensor_alerts"], 1)
        self.assertEqual(r_st.json()["sensor_alerts_cleared"], 1)

        # Legacy DB without sensor_alert_state / details_json -> alert_state: None, no 500
        old_db = self.root / "old_no_state.db"
        with sqlite3.connect(str(old_db)) as c:
            c.executescript(
                """
                CREATE TABLE events (
                    event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, class_name TEXT NOT NULL,
                    confidence REAL NOT NULL, bbox_json TEXT NOT NULL, camera_id TEXT NOT NULL,
                    captured_at TEXT NOT NULL, inference_ms REAL, snapshot_path TEXT,
                    status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    mqtt_published_at TEXT, uplink_forwarded_at TEXT, source TEXT NOT NULL DEFAULT 'camera'
                );
                CREATE TABLE sensor_readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, sensor_id TEXT NOT NULL, type TEXT NOT NULL,
                    value REAL NOT NULL, unit TEXT, measured_at TEXT NOT NULL,
                    received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at)
                VALUES ('env-old', 'temperature', 25.0, 'C', '2026-12-22T10:00:00.000+09:00');
                """
            )
        old_settings = BackendSettings(root=self.root, db_path=old_db, snapshot_dir=Path("data/events"), shm_dir=shm_dir)
        old_client = TestClient(create_app(old_settings, service_checker=checker, clock=lambda: self.now_dt))
        r_old = old_client.get("/api/sensors")
        self.assertEqual(r_old.status_code, 200)
        self.assertIsNone(r_old.json()["items"][0]["alert_state"])


    def test_14_sustained_suppressed_breach_emits_alert_after_cooldown(self):
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        # t=0: 43 -> alert
        self.assertEqual(len(self._send(ing, 43.0)["alerts"]), 1)
        # t=10: 30 -> cleared
        self.now_dt += timedelta(seconds=10)
        self.assertEqual(self._send(ing, 30.0)["alerts"][0].event_type, "sensor_alert_cleared")
        # t=20: 45 -> suppressed (10s after clear < 60s)
        self.now_dt += timedelta(seconds=10)
        t_suppressed_start = self.now_dt
        self.assertEqual(self._send(ing, 45.0)["alerts"], [])

        # t=50 (30s after suppressed start < 60s) -> still 0 events
        self.now_dt += timedelta(seconds=30)
        self.assertEqual(self._send(ing, 50.0)["alerts"], [])

        # t=80 (60s after suppressed start) -> 1 sensor_alert with after_suppression=True
        self.now_dt += timedelta(seconds=30)
        r_after = self._send(ing, 50.0)
        self.assertEqual(len(r_after["alerts"]), 1)
        ev = r_after["alerts"][0]
        self.assertEqual(ev.event_type, "sensor_alert")
        self.assertFalse(ev.details["reminder"])
        self.assertTrue(ev.details["after_suppression"])

        # Continued 50C -> 0 additional events
        self.now_dt += timedelta(seconds=30)
        self.assertEqual(self._send(ing, 50.0)["alerts"], [])

        # t=140: normal 24C -> cleared with duration_sec measured from t=20 (120.0s)
        self.now_dt += timedelta(seconds=30)
        r_clr = self._send(ing, 24.0)
        self.assertEqual(len(r_clr["alerts"]), 1)
        clr = r_clr["alerts"][0]
        self.assertEqual(clr.event_type, "sensor_alert_cleared")
        self.assertEqual(clr.details["alert_event_id"], ev.event_id)
        self.assertEqual(clr.details["alert_since"], t_suppressed_start.isoformat(timespec="milliseconds"))
        self.assertAlmostEqual(clr.details["duration_sec"], 120.0)

    def test_15_reminder_after_suppression_uses_unsuppressed_time(self):
        cfg = dict(self.cfg)
        cfg["rules"] = [{"type": "temperature", "op": ">", "value": 40, "hysteresis": 1.0, "cooldown_sec": 60, "repeat_sec": 120}]
        ing = SensorIngestor(self.repo, cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)

        # Open -> clear -> suppressed at t=20 -> unsuppressed alert at t=80
        self._send(ing, 43.0)
        self.now_dt += timedelta(seconds=10)
        self._send(ing, 30.0)
        self.now_dt += timedelta(seconds=10)
        self._send(ing, 45.0)
        self.now_dt += timedelta(seconds=60)
        r_unsup = self._send(ing, 50.0)
        self.assertEqual(len(r_unsup["alerts"]), 1)
        self.assertTrue(r_unsup["alerts"][0].details["after_suppression"])

        # t=190 (110s after t=80 < 120s) -> no reminder yet
        self.now_dt += timedelta(seconds=110)
        self.assertEqual(self._send(ing, 50.0)["alerts"], [])

        # t=200 (120s after t=80) -> reminder=True
        self.now_dt += timedelta(seconds=10)
        r_rem = self._send(ing, 50.0)
        self.assertEqual(len(r_rem["alerts"]), 1)
        self.assertTrue(r_rem["alerts"][0].details["reminder"])

    @unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
    def test_16_backend_ignores_stale_rule_key_after_rule_change(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: self.now_mono, wall_clock=lambda: self.now_dt)
        self._send(ing, 43.0)  # creates alert under temperature:>:40.0

        shm_dir = self.root / "shm"
        shm_dir.mkdir(exist_ok=True)
        checker = MagicMock(spec=ServiceChecker)
        checker.check.return_value = None

        # App configured with new rule threshold 45 -> old 40.0 alert ignored -> alert_state is None
        s45 = BackendSettings(root=self.root, db_path=self.db_path, snapshot_dir=Path("data/events"), shm_dir=shm_dir, sensor_rule_keys=frozenset({"temperature:>:45.0"}))
        c45 = TestClient(create_app(s45, service_checker=checker, clock=lambda: self.now_dt))
        self.assertIsNone(c45.get("/api/sensors").json()["items"][0]["alert_state"])

        # App configured with rule 40 -> alert_state is alert
        s40 = BackendSettings(root=self.root, db_path=self.db_path, snapshot_dir=Path("data/events"), shm_dir=shm_dir, sensor_rule_keys=frozenset({"temperature:>:40.0"}))
        c40 = TestClient(create_app(s40, service_checker=checker, clock=lambda: self.now_dt))
        self.assertEqual(c40.get("/api/sensors").json()["items"][0]["alert_state"]["state"], "alert")


if __name__ == "__main__":
    unittest.main()
