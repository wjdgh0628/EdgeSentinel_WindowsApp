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




class TestWeek6Day2Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.repo = EventRepository(self.db_path)
        self.now_dt = datetime(2026, 12, 21, 14, 0, 0, tzinfo=KST)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_event(
        self,
        eid: str,
        captured_at: str,
        source: str = "camera",
        snapshot_path: str = None,
        published: bool = True,
        uplinked: bool = False,
    ) -> Event:
        ev = Event(
            event_id=eid,
            event_type="person_detected" if source == "camera" else "sensor_alert",
            class_name="person" if source == "camera" else "temperature",
            confidence=0.9 if source == "camera" else 1.0,
            bbox=[0, 0, 10, 10] if source == "camera" else [],
            camera_id="cam-01" if source == "camera" else "env-01",
            captured_at=captured_at,
            inference_ms=50.0 if source == "camera" else None,
            snapshot_path=snapshot_path,
            source=source,
        )
        self.assertTrue(self.repo.save(ev))
        if published:
            self.repo.mark_published(eid)
        if uplinked:
            self.repo.mark_uplinked(eid)
        return ev

    def test_17_retention_boundary_exact_cutoff_kept_1ms_before_deleted(self):
        cutoff = "2026-11-21T14:00:00.000+09:00"
        self._make_event("ev-old", "2026-11-21T13:59:59.999+09:00")
        self._make_event("ev-eq", cutoff)
        self._make_event("ev-new", "2026-11-21T14:00:00.001+09:00")

        res = self.repo.delete_events_before(cutoff)
        self.assertEqual(res["deleted"], 1)
        remaining = {e.event_id for e in self.repo.recent(limit=10)}
        self.assertEqual(remaining, {"ev-eq", "ev-new"})

    def test_18_retention_batch_loop_deletes_all(self):
        cutoff = "2026-11-21T14:00:00.000+09:00"
        for i in range(10):
            ts = f"2026-11-01T10:00:{i:02d}.000+09:00"
            self._make_event(f"ev-{i}", ts)

        res = self.repo.delete_events_before(cutoff, batch=3)
        self.assertEqual(res["deleted"], 10)
        self.assertEqual(res["deleted_unforwarded"], 10)
        self.assertEqual(len(self.repo.recent(limit=20)), 0)

    def test_19_open_alert_event_protected_from_retention(self):
        cfg = {
            "stale_sec": 60,
            "allowed_types": {"temperature": {"unit": "C", "min": -40, "max": 125}},
            "rules": [{"type": "temperature", "op": ">", "value": 40.0, "hysteresis": 1.0, "cooldown_sec": 60}],
        }
        old_dt = datetime(2026, 10, 1, 10, 0, 0, tzinfo=KST)
        ing = SensorIngestor(self.repo, cfg, clock=lambda: 100.0, wall_clock=lambda: old_dt)
        payload = json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 45.0, "unit": "C", "ts": old_dt.isoformat(timespec="milliseconds")})
        out = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        alert_eid = out["alerts"][0].event_id
        self._make_event("ev-normal-old", "2026-10-01T10:00:01.000+09:00")

        res = self.repo.delete_events_before("2026-11-21T00:00:00.000+09:00")
        self.assertEqual(res["deleted"], 1)
        remaining = {e.event_id for e in self.repo.recent(limit=10)}
        self.assertEqual(remaining, {alert_eid})

    def test_20_snapshot_file_removal_and_missing_or_outside_safe(self):
        from system_monitor.retention import remove_snapshot_files

        snap_dir = self.root / "data" / "events" / "2026-10-01"
        snap_dir.mkdir(parents=True, exist_ok=True)
        existing = snap_dir / "a.jpg"
        existing.write_bytes(b"jpg-bytes")
        outside = Path(self.tmp.name).parent / "outside_should_stay.txt"

        self._make_event("ev-1", "2026-10-01T10:00:00.000+09:00", snapshot_path="data/events/2026-10-01/a.jpg")
        self._make_event("ev-2", "2026-10-01T10:00:01.000+09:00", snapshot_path="data/events/2026-10-01/missing.jpg")

        res = self.repo.delete_events_before("2026-11-21T00:00:00.000+09:00")
        # Repository must not delete files itself
        self.assertTrue(existing.exists())
        self.assertEqual(len(res["snapshot_paths"]), 2)

        removed = remove_snapshot_files(self.root, res["snapshot_paths"] + ["../outside_should_stay.txt"])
        self.assertEqual(removed, 1)
        self.assertFalse(existing.exists())
        self.assertFalse(outside.exists())

    def test_21_deleted_unforwarded_and_unpublished_counts(self):
        cutoff = "2026-11-21T00:00:00.000+09:00"
        # camera: unpub + unforwarded
        self._make_event("c1", "2026-10-01T10:00:00.000+09:00", source="camera", published=False, uplinked=False)
        # camera: pub + uplinked
        self._make_event("c2", "2026-10-01T10:00:01.000+09:00", source="camera", published=True, uplinked=True)
        # sensor: unpub (should NOT count in deleted_unpublished) + unforwarded
        self._make_event("s1", "2026-10-01T10:00:02.000+09:00", source="sensor", published=False, uplinked=False)

        res = self.repo.delete_events_before(cutoff)
        self.assertEqual(res["deleted"], 3)
        self.assertEqual(res["deleted_unforwarded"], 2)
        self.assertEqual(res["deleted_unpublished"], 1)

    def test_22_uplink_age_limit_and_expired_warning(self):
        min_cap = (self.now_dt - timedelta(hours=72)).isoformat(timespec="milliseconds")
        old_ts = (self.now_dt - timedelta(hours=73)).isoformat(timespec="milliseconds")
        new_ts = (self.now_dt - timedelta(hours=1)).isoformat(timespec="milliseconds")
        self._make_event("ev-expired", old_ts, uplinked=False)
        self._make_event("ev-fresh", new_ts, uplinked=False)

        pending = self.repo.pending_uplink(limit=20, min_captured_at=min_cap)
        self.assertEqual([e.event_id for e in pending], ["ev-fresh"])

        stats = self.repo.uplink_stats(min_captured_at=min_cap)
        self.assertEqual(stats["uplink_backlog"], 1)
        self.assertEqual(stats["uplink_expired"], 1)

        stamp = self.now_dt.isoformat(timespec="seconds")
        health = {"timestamp": stamp, "status": "ok", "ai_engine": "ok", "components": {"disk": {"status": "ok", "percent": 30}}}
        # disabled -> no uplink_backlog_expired warning
        st_dis = build_system_status(
            sources={"health": health, "gateway_status": None, "uplink": {"timestamp": stamp, "uplink_enabled": False, "uplink_backlog": 1, "expired": 1}, "sensors": None},
            services=None,
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertNotIn("uplink_backlog_expired", st_dis["warnings"])
        self.assertEqual(st_dis["components"]["uplink"]["expired"], 1)

        # enabled -> uplink_backlog_expired warning present
        st_en = build_system_status(
            sources={"health": health, "gateway_status": None, "uplink": {"timestamp": stamp, "uplink_enabled": True, "uplink_connected": True, "uplink_backlog": 1, "expired": 1}, "sensors": None},
            services=None,
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertIn("uplink_backlog_expired", st_en["warnings"])
        self.assertEqual(st_en["overall"], "ok")

    def test_23_db_size_mb_includes_wal_and_triggers_warning(self):
        from system_monitor.retention import db_size_mb

        db_f = self.root / "sized.db"
        wal_f = Path(str(db_f) + "-wal")
        db_f.write_bytes(b"0" * (1024 * 1024))       # 1.0 MB
        wal_f.write_bytes(b"1" * (512 * 1024))       # 0.5 MB
        self.assertEqual(db_size_mb(db_f), 1.5)

        stamp = self.now_dt.isoformat(timespec="seconds")
        health_high = {
            "timestamp": stamp,
            "status": "ok",
            "ai_engine": "ok",
            "components": {
                "disk": {"status": "ok", "percent": 30},
                "storage": {"db_size_mb": 1025.0, "db_warn_mb": 1024.0, "last_cleanup": None},
            },
        }
        st_high = build_system_status(
            sources={"health": health_high, "gateway_status": None, "uplink": None, "sensors": None},
            services=None,
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertIn("db_size_high", st_high["warnings"])
        self.assertEqual(st_high["overall"], "ok")
        self.assertEqual(st_high["components"]["storage"]["db_size_mb"], 1025.0)

        health_ok = {
            "timestamp": stamp,
            "status": "ok",
            "ai_engine": "ok",
            "components": {
                "disk": {"status": "ok", "percent": 30},
                "storage": {"db_size_mb": 1024.0, "db_warn_mb": 1024.0, "last_cleanup": None},
            },
        }
        st_ok = build_system_status(
            sources={"health": health_ok, "gateway_status": None, "uplink": None, "sensors": None},
            services=None,
            now_dt=self.now_dt,
            device_id="orangepi-01",
        )
        self.assertNotIn("db_size_high", st_ok["warnings"])

    def test_24_ai_engine_setup_logging_uses_rotating_file_handler(self):
        import logging
        import logging.handlers
        from ai_engine.main import setup_logging

        log_cfg = {"level": "INFO", "file": "logs/test_rot.log", "max_bytes": 12345, "backup_count": 3}
        setup_logging(log_cfg, project_root=self.root)
        root_logger = logging.getLogger()
        rot_handlers = [h for h in root_logger.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
        self.assertEqual(len(rot_handlers), 1)
        self.assertEqual(rot_handlers[0].maxBytes, 12345)
        self.assertEqual(rot_handlers[0].backupCount, 3)
        for h in list(root_logger.handlers):
            h.close()
            root_logger.removeHandler(h)

    def test_25_resolve_storage_retention_returns_configured_values(self):
        from system_monitor.retention import resolve_storage_retention

        res = resolve_storage_retention({"event_retention_days": 30, "snapshot_retention_days": 7, "db_warn_mb": 512})
        self.assertEqual(res["event_retention_days"], 30)
        self.assertEqual(res["snapshot_retention_days"], 7)
        self.assertEqual(res["db_warn_mb"], 512.0)

    @unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
    def test_26_backend_stats_uplink_backlog_and_expired_readonly(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        old_ts = (self.now_dt - timedelta(hours=80)).isoformat(timespec="milliseconds")
        new_ts = (self.now_dt - timedelta(hours=2)).isoformat(timespec="milliseconds")
        self._make_event("ev-exp-1", old_ts, uplinked=False)
        self._make_event("ev-exp-2", old_ts, uplinked=False)
        self._make_event("ev-cur-1", new_ts, uplinked=False)
        self._make_event("ev-done-1", new_ts, uplinked=True)

        before_bytes = self.db_path.read_bytes()
        shm_dir = self.root / "shm"
        shm_dir.mkdir(exist_ok=True)
        checker = MagicMock(spec=ServiceChecker)
        checker.check.return_value = None
        settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            shm_dir=shm_dir,
            uplink_max_backlog_age_hours=72.0,
        )
        client = TestClient(create_app(settings, service_checker=checker, clock=lambda: self.now_dt))
        resp = client.get("/api/stats")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["uplink_backlog"], 1)
        self.assertEqual(body["uplink_expired"], 2)
        # Verify DB untouched (read-only)
        self.assertEqual(self.db_path.read_bytes(), before_bytes)




class TestWeek6Day3LanSensorSecurity(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def _parse_mosquitto_conf(self, conf_path: Path):
        global_opts = {}
        listeners = {}
        cur_listener = None
        for raw in conf_path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            key = parts[0]
            val = " ".join(parts[1:])
            if key == "listener":
                cur_listener = parts[1]
                listeners[cur_listener] = {"bind": parts[2] if len(parts) > 2 else None, "opts": {}}
            elif cur_listener is None:
                global_opts[key] = val
            else:
                listeners[cur_listener]["opts"][key] = val
        return global_opts, listeners

    def test_27_mosquitto_conf_listeners_and_auth(self):
        conf = self.ROOT / "deploy" / "mosquitto" / "edgesentinel.conf"
        self.assertTrue(conf.is_file())
        global_opts, listeners = self._parse_mosquitto_conf(conf)
        self.assertEqual(global_opts.get("per_listener_settings"), "true")
        self.assertIn("1883", listeners)
        self.assertEqual(listeners["1883"]["bind"], "127.0.0.1")
        self.assertEqual(listeners["1883"]["opts"].get("allow_anonymous"), "true")
        self.assertIn("1885", listeners)
        self.assertEqual(listeners["1885"]["opts"].get("allow_anonymous"), "false")
        self.assertTrue(listeners["1885"]["opts"].get("password_file"))
        self.assertTrue(listeners["1885"]["opts"].get("acl_file"))

    def test_28_mosquitto_acl_write_only_pattern(self):
        acl = self.ROOT / "deploy" / "mosquitto" / "edgesentinel.acl"
        self.assertTrue(acl.is_file())
        rules = [
            line.strip()
            for line in acl.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(rules, ["pattern write edgesentinel/sensor/%u/data"])
        for r in rules:
            tokens = r.split()
            self.assertNotIn("read", tokens)
            self.assertNotIn("readwrite", tokens)

    def test_29_acl_pattern_matches_gateway_sensor_topic(self):
        import yaml

        cfg = yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        gw_topic = cfg["sensors"]["topic"]
        acl_lines = [
            line.strip()
            for line in (self.ROOT / "deploy" / "mosquitto" / "edgesentinel.acl").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        acl_topic = acl_lines[0].split()[2]
        self.assertEqual(acl_topic.replace("%u", "+"), gw_topic)

    def test_30_sensor_user_script_syntax_and_id_validation(self):
        import subprocess

        script = str(self.ROOT / "scripts" / "sensor_user.sh")
        chk = subprocess.run(["bash", "-n", script], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        ok = subprocess.run(["bash", script, "validate", "env-01"], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)

        for bad_id in ("a/b", "a+b", "#", "a.b", "a" * 33, ""):
            res = subprocess.run(["bash", script, "validate", bad_id], capture_output=True, text=True)
            self.assertNotEqual(res.returncode, 0, f"Expected rejection for sensor_id={bad_id!r}")

    def test_31_sim_sensor_username_and_env_password(self):
        from scripts.sim_sensor import parse_args, resolve_password

        args = parse_args(["--host", "10.1.204.165", "--port", "1885", "--username", "env-lan-01"])
        self.assertEqual(args.sensor_id, "env-lan-01")
        self.assertEqual(args.username, "env-lan-01")
        self.assertEqual(args.password_env, "EDGESENTINEL_SENSOR_PASSWORD")
        self.assertEqual(
            resolve_password(args, env={"EDGESENTINEL_SENSOR_PASSWORD": "secret-pw"}),
            "secret-pw",
        )
        # Explicit --sensor-id overrides default from --username
        args2 = parse_args(["--username", "env-lan-01", "--sensor-id", "env-other", "--password-env", "MY_PW"])
        self.assertEqual(args2.sensor_id, "env-other")
        self.assertEqual(resolve_password(args2, env={"MY_PW": "pw2"}), "pw2")
        # Default without --username keeps env-01
        args3 = parse_args([])
        self.assertEqual(args3.sensor_id, "env-01")
        self.assertIsNone(resolve_password(args3, env={"EDGESENTINEL_SENSOR_PASSWORD": "ignored"}))




class TestWeek6Day4OpsAndPackaging(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def _base_cfg(self):
        import yaml

        return yaml.safe_load((self.ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))

    def test_32_validate_config_current_ok_and_all_error_rules(self):
        import copy
        from system_monitor.config_check import validate_config

        base = self._base_cfg()
        self.assertEqual(validate_config(base), [])

        # op ==
        c = copy.deepcopy(base)
        c["sensors"]["rules"][0]["op"] = "=="
        self.assertTrue(validate_config(c))

        # out-of-range value
        c = copy.deepcopy(base)
        c["sensors"]["rules"][0]["value"] = 999
        self.assertTrue(validate_config(c))

        # negative hysteresis
        c = copy.deepcopy(base)
        c["sensors"]["rules"][0]["hysteresis"] = -1.0
        self.assertTrue(validate_config(c))

        # duplicate rule_key
        c = copy.deepcopy(base)
        c["sensors"]["rules"].append(dict(c["sensors"]["rules"][0]))
        self.assertTrue(validate_config(c))

        # retention days inversion
        c = copy.deepcopy(base)
        c["storage"]["event_retention_days"] = 3
        c["storage"]["snapshot_retention_days"] = 7
        self.assertTrue(validate_config(c))

        # LAN open without token_env
        c = copy.deepcopy(base)
        c["backend"]["host"] = "0.0.0.0"
        c["backend"]["token_env"] = ""
        self.assertTrue(validate_config(c))

        # invalid port
        c = copy.deepcopy(base)
        c["mqtt"]["port"] = 70000
        self.assertTrue(validate_config(c))

        # invalid device_id
        c = copy.deepcopy(base)
        c["device_id"] = "bad/id!"
        self.assertTrue(validate_config(c))

    def test_33_check_config_cli_exit_codes(self):
        import yaml
        from scripts.check_config import main as check_main

        self.assertEqual(check_main(["--config", str(self.ROOT / "config" / "config.yaml")]), 0)

        with tempfile.TemporaryDirectory() as td:
            bad_cfg = self._base_cfg()
            bad_cfg["sensors"]["rules"][0]["op"] = "=="
            bad_path = Path(td) / "bad.yaml"
            bad_path.write_text(yaml.safe_dump(bad_cfg), encoding="utf-8")
            self.assertEqual(check_main(["--config", str(bad_path)]), 2)

    def test_34_services_exit_2_on_invalid_config(self):
        import yaml
        from backend.main import main as backend_main
        from iot_gateway.main import main as gateway_main
        from system_monitor.main import main as monitor_main

        with tempfile.TemporaryDirectory() as td:
            bad_cfg = self._base_cfg()
            bad_cfg["device_id"] = ""
            bad_path = Path(td) / "bad.yaml"
            bad_path.write_text(yaml.safe_dump(bad_cfg), encoding="utf-8")

            self.assertEqual(gateway_main(config_path=bad_path), 2)
            self.assertEqual(monitor_main(config_path=bad_path), 2)
            self.assertEqual(backend_main(config_path=bad_path), 2)

    def test_35_backup_db_online_wal_keep_and_space_guard(self):
        from scripts.backup_db import backup_database

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "edgesentinel.db"
            dest_dir = root / "backups"
            repo = EventRepository(db_path)
            for i in range(3):
                ev = Event(
                    event_id=f"bk-{i}",
                    event_type="person_detected",
                    class_name="person",
                    confidence=0.9,
                    bbox=[0, 0, 10, 10],
                    camera_id="cam-01",
                    captured_at=f"2026-12-21T10:00:0{i}.000+09:00",
                    inference_ms=50.0,
                )
                repo.save(ev)

            # Open another WAL writer with an uncommitted INSERT
            writer = sqlite3.connect(str(db_path), isolation_level=None)
            writer.execute("BEGIN IMMEDIATE")
            writer.execute(
                "INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, captured_at, source) "
                "VALUES ('bk-uncommitted', 'person_detected', 'person', 0.9, '[]', 'cam-01', '2026-12-21T10:01:00.000+09:00', 'camera')"
            )
            try:
                t0 = datetime(2026, 12, 21, 3, 30, 0, tzinfo=KST)
                r1 = backup_database(db_path, dest_dir, keep=2, now_dt=t0)
                chk = sqlite3.connect(r1["path"])
                self.assertEqual(chk.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
                self.assertEqual(chk.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)
                chk.close()
            finally:
                writer.execute("ROLLBACK")
                writer.close()

            # 3 total backups with keep=2 -> only 2 remain
            backup_database(db_path, dest_dir, keep=2, now_dt=t0 + timedelta(seconds=10))
            r3 = backup_database(db_path, dest_dir, keep=2, now_dt=t0 + timedelta(seconds=20))
            self.assertEqual(r3["pruned"], 1)
            self.assertEqual(len(list(dest_dir.glob("edgesentinel-*.db"))), 2)

            # Insufficient free space -> error
            with self.assertRaises(RuntimeError):
                backup_database(db_path, dest_dir, keep=2, now_dt=t0 + timedelta(seconds=30), free_bytes_fn=lambda _: 10)

    def test_36_install_sh_syntax_idempotency_and_env_preservation(self):
        import os
        import subprocess

        script = str(self.ROOT / "scripts" / "install.sh")
        chk = subprocess.run(["bash", "-n", script], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)

        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ)
            env["DESTDIR"] = td
            # Dry run
            dr = subprocess.run(["bash", script, "--dry-run"], env=env, capture_output=True, text=True)
            self.assertEqual(dr.returncode, 0, dr.stderr)
            self.assertFalse((Path(td) / "etc" / "systemd" / "system").exists())

            # First real run into DESTDIR
            r1 = subprocess.run(["bash", script, "--with-mosquitto", "--with-journald"], env=env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            be_env = Path(td) / "etc" / "edgesentinel" / "backend.env"
            self.assertTrue(be_env.is_file())
            be_env.write_text("EDGESENTINEL_BACKEND_TOKEN=my-secret-token-123456\n", encoding="utf-8")

            # Second run -> idempotent ("변경 없음") and preserves backend.env
            r2 = subprocess.run(["bash", script, "--with-mosquitto", "--with-journald"], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            self.assertIn("변경 없음", r2.stdout)
            self.assertEqual(be_env.read_text(encoding="utf-8"), "EDGESENTINEL_BACKEND_TOKEN=my-secret-token-123456\n")

    def test_37_service_files_restart_prevent_and_timer_keys(self):
        for name in (
            "edgesentinel-gateway.service",
            "edgesentinel-monitor.service",
            "edgesentinel-backend.service",
        ):
            content = (self.ROOT / "deploy" / name).read_text(encoding="utf-8")
            self.assertIn("RestartPreventExitStatus=2", content, f"Missing RestartPreventExitStatus=2 in {name}")

        timer_txt = (self.ROOT / "deploy" / "edgesentinel-backup.timer").read_text(encoding="utf-8")
        for key in ("OnCalendar=", "Persistent=true", "RandomizedDelaySec=", "WantedBy=timers.target"):
            self.assertIn(key, timer_txt)


if __name__ == "__main__":
    unittest.main()
