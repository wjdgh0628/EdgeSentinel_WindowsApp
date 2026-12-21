import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from database.db import SCHEMA, connect, init_db
from database.event_repository import EventRepository
from database.models import Event


def make_event(event_id: str, captured_at: str, snapshot_path: str = None, source: str = "camera") -> Event:
    return Event(
        event_id=event_id,
        event_type="person_detected",
        class_name="person",
        confidence=0.9,
        bbox=[10, 20, 100, 200],
        camera_id="cam-01",
        captured_at=captured_at,
        inference_ms=58.0,
        snapshot_path=snapshot_path,
        source=source,
    )


class TestWeek4Day1Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db_path = self.root / "edgesentinel.db"

    def test_migrate_from_week3_schema_is_idempotent_and_preserves_rows(self):
        # Create Week 3 schema (without uplink_forwarded_at, source, or sensor_readings)
        conn = sqlite3.connect(str(self.db_path))
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, captured_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("legacy-1", "person_detected", "person", 0.88, json.dumps([1, 2, 3, 4]), "cam-01", "2026-12-17T10:00:00+09:00"),
        )
        conn.commit()
        conn.close()

        # Run init_db twice — must be safe and idempotent
        init_db(self.db_path)
        init_db(self.db_path)

        with connect(self.db_path) as conn:
            row = conn.execute("SELECT event_id, source, uplink_forwarded_at FROM events WHERE event_id='legacy-1'").fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["source"], "camera")
            self.assertIsNone(row["uplink_forwarded_at"])
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sensor_readings'"
            ).fetchone()
            self.assertIsNotNone(tbl)

    def test_pending_uplink_ordered_by_captured_at_asc(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e-late", "2026-12-17T10:00:03+09:00"))
        repo.save(make_event("e-early", "2026-12-17T10:00:01+09:00"))
        repo.save(make_event("e-mid", "2026-12-17T10:00:02+09:00"))

        pending = repo.pending_uplink(limit=10)
        self.assertEqual([e.event_id for e in pending], ["e-early", "e-mid", "e-late"])

    def test_mark_uplinked_once_and_removes_from_pending(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))
        self.assertTrue(repo.mark_uplinked("e1"))
        with connect(self.db_path) as conn:
            ts1 = conn.execute("SELECT uplink_forwarded_at FROM events WHERE event_id='e1'").fetchone()[0]
        self.assertTrue(repo.mark_uplinked("e1"))
        with connect(self.db_path) as conn:
            ts2 = conn.execute("SELECT uplink_forwarded_at FROM events WHERE event_id='e1'").fetchone()[0]
        self.assertEqual(ts1, ts2)
        self.assertFalse(repo.mark_uplinked("missing-id"))
        self.assertEqual(repo.pending_uplink(), [])

    def test_uplink_stats_backlog_and_kst_iso(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))
        repo.save(make_event("e2", "2026-12-17T10:00:02+09:00"))

        s1 = repo.uplink_stats()
        self.assertEqual(s1["uplink_backlog"], 2)
        self.assertIsNone(s1["last_uplinked_at"])

        repo.mark_uplinked("e1")
        s2 = repo.uplink_stats()
        self.assertEqual(s2["uplink_backlog"], 1)
        self.assertIsNotNone(s2["last_uplinked_at"])
        self.assertIn("+09:00", s2["last_uplinked_at"])

    def test_clear_snapshots_keeps_pending_uplink_event_row(self):
        repo = EventRepository(self.db_path)
        repo.save(make_event("e-snap", "2026-12-17T10:00:01+09:00", snapshot_path="data/events/2026/12/17/e-snap.jpg"))
        self.assertTrue(repo.clear_snapshots(["data/events/2026/12/17/e-snap.jpg"]))

        ev = repo.get("e-snap")
        self.assertIsNotNone(ev)
        self.assertIsNone(ev.snapshot_path)
        self.assertEqual([e.event_id for e in repo.pending_uplink()], ["e-snap"])

    def test_event_to_payload_includes_source(self):
        ev = make_event("e-src", "2026-12-17T10:00:01+09:00", source="camera")
        payload = ev.to_payload("orangepi-01")
        self.assertEqual(payload["source"], "camera")
        self.assertEqual(payload["device_id"], "orangepi-01")
        self.assertEqual(payload["schema_version"], 1)


    def test_safe_add_column_ignores_duplicate_column_name(self):
        from database.db import _safe_add_column

        init_db(self.db_path)
        with connect(self.db_path) as conn:
            # Column already exists — must not raise
            _safe_add_column(conn, "ALTER TABLE events ADD COLUMN source TEXT NOT NULL DEFAULT 'camera'")
            _safe_add_column(conn, "ALTER TABLE events ADD COLUMN uplink_forwarded_at TEXT")

    def test_uplink_topic_format(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        bridge = UplinkBridge(MagicMock(), repo, "edgesentinel/{device_id}", "orangepi-01")
        self.assertEqual(bridge.topic, "edgesentinel/orangepi-01/ai/event")

    def test_uplink_marks_only_after_puback(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))

        mqtt = MagicMock()
        mqtt.is_connected = True
        info = MagicMock()
        info.is_published.return_value = False
        mqtt.publish_tracked.return_value = info

        bridge = UplinkBridge(mqtt, repo, "edgesentinel/{device_id}", "orangepi-01")
        bridge.step()
        self.assertEqual(bridge.sent_count, 1)
        self.assertEqual(len(repo.pending_uplink()), 1)

        # Still pending — must NOT re-send while in _pending
        bridge.step()
        self.assertEqual(mqtt.publish_tracked.call_count, 1)

        # PUBACK arrives
        info.is_published.return_value = True
        bridge.step()
        self.assertEqual(bridge.confirmed_count, 1)
        self.assertEqual(repo.pending_uplink(), [])

    def test_uplink_skips_when_disconnected_then_sends_in_order(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        repo.save(make_event("e2", "2026-12-17T10:00:02+09:00"))
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))

        mqtt = MagicMock()
        mqtt.is_connected = False
        sent_ids = []

        def fake_pub(topic, payload):
            sent_ids.append(payload["event_id"])
            info = MagicMock()
            info.is_published.return_value = True
            return info

        mqtt.publish_tracked.side_effect = fake_pub
        bridge = UplinkBridge(mqtt, repo, "edgesentinel/{device_id}", "orangepi-01")

        bridge.step()
        self.assertEqual(sent_ids, [])
        mqtt.ensure_connected.assert_called_once()

        mqtt.is_connected = True
        bridge.step()
        self.assertEqual(sent_ids, ["e1", "e2"])

    def test_uplink_ack_timeout_resends_and_increments_timeout_count(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))

        now = 0.0
        mqtt = MagicMock()
        mqtt.is_connected = True
        info1 = MagicMock()
        info1.is_published.return_value = False
        info2 = MagicMock()
        info2.is_published.return_value = True
        mqtt.publish_tracked.side_effect = [info1, info2]

        bridge = UplinkBridge(
            mqtt, repo, "edgesentinel/{device_id}", "orangepi-01", ack_timeout_sec=30.0, clock=lambda: now
        )
        bridge.step()
        self.assertEqual(bridge.sent_count, 1)

        now = 29.0
        bridge.step()
        self.assertEqual(bridge.timeout_count, 0)
        self.assertEqual(bridge.sent_count, 1)

        now = 30.0
        bridge.step()
        self.assertEqual(bridge.timeout_count, 1)
        self.assertEqual(bridge.sent_count, 2)

        bridge.poll()
        self.assertEqual(bridge.confirmed_count, 1)
        self.assertEqual(repo.pending_uplink(), [])

    def test_uplink_retries_mark_uplinked_on_next_step_after_db_failure(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        ev = make_event("e1", "2026-12-17T10:00:01+09:00")
        repo.save(ev)

        orig_mark = repo.mark_uplinked
        calls = {"n": 0}

        def flaky_mark(eid):
            calls["n"] += 1
            if calls["n"] == 1:
                return False
            return orig_mark(eid)

        repo.mark_uplinked = flaky_mark

        mqtt = MagicMock()
        mqtt.is_connected = True
        info = MagicMock()
        info.is_published.return_value = True
        mqtt.publish_tracked.return_value = info

        bridge = UplinkBridge(mqtt, repo, "edgesentinel/{device_id}", "orangepi-01")
        bridge.step()  # sends
        bridge.step()  # PUBACK -> mark_uplinked fails -> stored in _acked_unmarked; must NOT resend
        self.assertEqual(mqtt.publish_tracked.call_count, 1)
        self.assertEqual(len(repo.pending_uplink()), 1)

        bridge.step()  # retries mark_uplinked -> succeeds
        self.assertEqual(mqtt.publish_tracked.call_count, 1)
        self.assertEqual(repo.pending_uplink(), [])

    def test_uplink_rate_limit_max_per_sec(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        for i in range(5):
            repo.save(make_event(f"e{i}", f"2026-12-17T10:00:0{i}+09:00"))

        now = 0.0
        mqtt = MagicMock()
        mqtt.is_connected = True
        info = MagicMock()
        info.is_published.return_value = True
        mqtt.publish_tracked.return_value = info

        bridge = UplinkBridge(
            mqtt, repo, "edgesentinel/{device_id}", "orangepi-01", batch_size=20, max_per_sec=2, clock=lambda: now
        )
        bridge.step()
        self.assertEqual(bridge.sent_count, 2)

        now = 0.5  # +1 token
        bridge.step()
        self.assertEqual(bridge.sent_count, 3)

        now = 1.5  # +2 tokens -> remaining 2 sent
        bridge.step()
        self.assertEqual(bridge.sent_count, 5)

    def test_build_gateway_status_uplink_missing_stale_and_fresh(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.status import build_gateway_status

        KST = timezone(timedelta(hours=9))
        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))
        spool_dir = self.root / "spool"
        shm_path = self.root / "uplink.json"
        now_dt = datetime(2026, 12, 17, 15, 0, 0, tzinfo=KST)

        # 1. Missing uplink.json
        s_miss = build_gateway_status(repo, spool_dir, True, now_dt.isoformat(), uplink_shm_path=shm_path, now_dt=now_dt)
        self.assertFalse(s_miss["uplink_enabled"])
        self.assertFalse(s_miss["uplink_connected"])
        self.assertEqual(s_miss["uplink_backlog"], 1)

        # 2. Stale uplink.json (> 30s old)
        stale_ts = (now_dt - timedelta(seconds=45)).isoformat()
        shm_path.write_text(
            json.dumps({"timestamp": stale_ts, "uplink_enabled": True, "uplink_connected": True, "uplink_backlog": 0}),
            encoding="utf-8",
        )
        s_stale = build_gateway_status(repo, spool_dir, True, now_dt.isoformat(), uplink_shm_path=shm_path, now_dt=now_dt)
        self.assertFalse(s_stale["uplink_connected"])
        self.assertEqual(s_stale["uplink_backlog"], 1)

        # 3. Fresh uplink.json
        fresh_ts = (now_dt - timedelta(seconds=5)).isoformat()
        shm_path.write_text(
            json.dumps({
                "timestamp": fresh_ts,
                "uplink_enabled": True,
                "uplink_connected": True,
                "uplink_backlog": 1,
                "last_uplinked_at": "2026-12-17T14:59:50+09:00",
            }),
            encoding="utf-8",
        )
        s_ok = build_gateway_status(repo, spool_dir, True, now_dt.isoformat(), uplink_shm_path=shm_path, now_dt=now_dt)
        self.assertTrue(s_ok["uplink_enabled"])
        self.assertTrue(s_ok["uplink_connected"])
        self.assertEqual(s_ok["uplink_backlog"], 1)
        self.assertEqual(s_ok["last_uplinked_at"], "2026-12-17T14:59:50+09:00")

    def test_uplink_no_timeout_or_resend_during_disconnect(self):
        from unittest.mock import MagicMock
        from iot_gateway.uplink import UplinkBridge

        repo = EventRepository(self.db_path)
        repo.save(make_event("e1", "2026-12-17T10:00:01+09:00"))

        now = 0.0
        mqtt = MagicMock()
        mqtt.is_connected = True
        info1 = MagicMock()
        info1.is_published.return_value = False
        info2 = MagicMock()
        info2.is_published.return_value = True
        mqtt.publish_tracked.side_effect = [info1, info2]

        bridge = UplinkBridge(
            mqtt, repo, "edgesentinel/{device_id}", "orangepi-01", ack_timeout_sec=30.0, clock=lambda: now
        )
        bridge.step()
        self.assertEqual(bridge.sent_count, 1)

        # Disconnect for 60s (> ack_timeout_sec): must NOT time out or re-send
        mqtt.is_connected = False
        for now in (20.0, 40.0, 60.0):
            bridge.step()
        self.assertEqual(bridge.timeout_count, 0)
        self.assertEqual(bridge.sent_count, 1)

        # Reconnect at t=60: sent_ts resets to 60 -> no timeout at t=60 or t=89
        mqtt.is_connected = True
        bridge.step()
        self.assertEqual(bridge.timeout_count, 0)
        self.assertEqual(bridge.sent_count, 1)
        now = 89.0
        bridge.step()
        self.assertEqual(bridge.timeout_count, 0)
        self.assertEqual(bridge.sent_count, 1)

        # Connected for >= 30s without PUBACK -> times out and resends
        now = 90.0
        bridge.step()
        self.assertEqual(bridge.timeout_count, 1)
        self.assertEqual(bridge.sent_count, 2)



class TestWeek4Sensors(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.repo = EventRepository(self.db_path)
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
                {"type": "temperature", "op": ">", "value": 40, "cooldown_sec": 60},
                {"type": "humidity", "op": ">", "value": 85, "cooldown_sec": 60},
            ],
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_reading_and_rejections(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        now = 100.0
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: now, wall_clock=lambda: fixed_dt)

        good = json.dumps({
            "schema_version": 1,
            "sensor_id": "env-01",
            "type": "temperature",
            "value": 24.3,
            "unit": "C",
            "ts": "2026-12-21T10:00:00+09:00",
        })
        res = ing.handle_message("edgesentinel/sensor/env-01/data", good)
        self.assertTrue(res["accepted"])
        latest = self.repo.latest_readings()
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["sensor_id"], "env-01")
        self.assertAlmostEqual(latest[0]["value"], 24.3)

        bad_cases = [
            ("edgesentinel/sensor/env-01/data", "{corrupt", "invalid_json"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 2, "sensor_id": "env-01", "type": "temperature", "value": 20, "unit": "C"}), "invalid_schema_version"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 1, "sensor_id": "bad id!", "type": "temperature", "value": 20, "unit": "C"}), "invalid_sensor_id"),
            ("edgesentinel/sensor/env-02/data", json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 20, "unit": "C"}), "sensor_id_mismatch"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "pressure", "value": 100, "unit": "Pa"}), "disallowed_type"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 150.0, "unit": "C"}), "out_of_range"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 25.0, "unit": "F"}), "unit_mismatch"),
            ("edgesentinel/sensor/env-01/data", json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": True, "unit": "C"}), "invalid_value"),
            ("edgesentinel/sensor/env-01/data", '{"schema_version":1,"sensor_id":"env-01","type":"temperature","value":NaN,"unit":"C"}', "invalid_value"),
        ]
        for topic, payload, expected_reason in bad_cases:
            r = ing.handle_message(topic, payload)
            self.assertFalse(r["accepted"], f"Expected rejection for {expected_reason}")
            self.assertEqual(r["reason"], expected_reason)

        self.assertEqual(len(self.repo.readings("env-01")), 1)
        self.assertEqual(ing.saved, 1)

    def test_missing_ts_and_clock_skew_replaced(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, 123000, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)

        # Missing ts
        p1 = json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 22.0, "unit": "C"})
        r1 = ing.handle_message("edgesentinel/sensor/env-01/data", p1)
        self.assertTrue(r1["accepted"])
        self.assertEqual(r1["reading"]["measured_at"], "2026-12-21T10:00:00.123+09:00")

        # Clock skew > 300s (1 hour ahead)
        p2 = json.dumps({
            "schema_version": 1, "sensor_id": "env-02", "type": "temperature",
            "value": 23.0, "unit": "C", "ts": "2026-12-21T11:00:00+09:00",
        })
        r2 = ing.handle_message("edgesentinel/sensor/env-02/data", p2)
        self.assertTrue(r2["accepted"])
        self.assertEqual(r2["reading"]["measured_at"], "2026-12-21T10:00:00.123+09:00")
        self.assertEqual(ing.ts_replaced, 2)

    def test_threshold_alert_and_cooldown(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        now_mono = 100.0
        now_dt = datetime(2026, 12, 21, 10, 0, 0, 500000, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: now_mono, wall_clock=lambda: now_dt)

        def send(val):
            payload = json.dumps({
                "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
                "value": val, "unit": "C", "ts": now_dt.isoformat(timespec="seconds"),
            })
            return ing.handle_message("edgesentinel/sensor/env-01/data", payload)

        # Exceeds 40 -> 1 alert
        r1 = send(45.0)
        self.assertEqual(len(r1["alerts"]), 1)
        ev = r1["alerts"][0]
        self.assertEqual(ev.event_type, "sensor_alert")
        self.assertEqual(ev.source, "sensor")
        self.assertEqual(ev.camera_id, "env-01")
        self.assertEqual(ev.class_name, "temperature")
        self.assertEqual(ev.bbox, [])
        self.assertIsNone(ev.snapshot_path)
        self.assertEqual(ev.captured_at, "2026-12-21T10:00:00.500+09:00")

        # Drop below threshold -> 1 clear event, then spike within cooldown (t+30s) -> suppressed (0 alert)
        now_mono = 110.0
        now_dt = now_dt + timedelta(seconds=10)
        r_clr = send(25.0)
        self.assertEqual(len(r_clr["alerts"]), 1)
        self.assertEqual(r_clr["alerts"][0].event_type, "sensor_alert_cleared")

        now_mono = 130.0
        now_dt = now_dt + timedelta(seconds=20)
        self.assertEqual(len(send(46.0)["alerts"]), 0)
        # Clear suppressed alert -> 0 event
        now_mono = 140.0
        now_dt = now_dt + timedelta(seconds=10)
        self.assertEqual(len(send(25.0)["alerts"]), 0)

        # After cooldown (60s after clear at t+40 -> t+100): spike again -> 2nd alert
        now_mono = 200.0
        now_dt = now_dt + timedelta(seconds=60)
        r3 = send(47.0)
        self.assertEqual(len(r3["alerts"]), 1)
        self.assertEqual(r3["alerts"][0].event_type, "sensor_alert")
        self.assertEqual(ing.alerts_created, 2)

    def test_sensor_event_uplink_only_not_local_unpublished(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import MagicMock
        from event_manager.publisher import EventPublisher
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)
        payload = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 50.0, "unit": "C", "ts": "2026-12-21T10:00:00+09:00",
        })
        res = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        self.assertEqual(len(res["alerts"]), 1)

        # Included in pending_uplink()
        uplink_rows = self.repo.pending_uplink()
        self.assertEqual(len(uplink_rows), 1)
        self.assertEqual(uplink_rows[0].source, "sensor")

        # Excluded from local unpublished() and publish_stats()
        self.assertEqual(self.repo.unpublished(), [])
        self.assertEqual(self.repo.publish_stats()["unpublished_count"], 0)

        # ai_engine EventPublisher.resend_unpublished() must NOT send sensor events locally
        mqtt_mock = MagicMock()
        mqtt_mock.is_connected = True
        pub = EventPublisher(mqtt_mock, self.repo, "edgesentinel/ai/event", "orangepi-01")
        pub.resend_unpublished()
        mqtt_mock.publish_tracked.assert_not_called()

    def test_stale_detection_and_health_components_sensors(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor
        from iot_gateway.shm import write_json_atomic
        from system_monitor.diagnostics import aggregate_health, check_sensors

        shm_path = Path(self.tmp.name) / "sensors.json"
        # 1) Missing file -> none
        self.assertEqual(check_sensors(shm_path), {"status": "none"})

        kst = timezone(timedelta(hours=9))
        now_mono = 0.0
        now_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: now_mono, wall_clock=lambda: now_dt)
        ing.handle_message(
            "edgesentinel/sensor/env-01/data",
            json.dumps({"schema_version": 1, "sensor_id": "env-01", "type": "temperature", "value": 24.0, "unit": "C"}),
        )

        # 2) Fresh -> ok
        write_json_atomic(shm_path, ing.snapshot_status())
        self.assertEqual(check_sensors(shm_path, now_dt=now_dt), {"status": "ok", "count": 1})

        # 3) After stale_sec (61s) -> stale
        now_mono = 61.0
        snap = ing.snapshot_status()
        self.assertTrue(snap["sensors"]["env-01"]["stale"])
        write_json_atomic(shm_path, snap)
        diag = check_sensors(shm_path, now_dt=now_dt)
        self.assertEqual(diag, {"status": "stale", "stale": ["env-01"]})

        # Stale sensors must NOT escalate overall health status
        overall = aggregate_health(
            "ok",
            30.0,
            {"status": "ok"},
            {"status": "ok"},
            {"status": "ok"},
        )
        self.assertEqual(overall, "ok")

    def test_delete_readings_before(self):
        self.repo.save_reading("env-01", "temperature", 20.0, "C", "2026-11-01T10:00:00.000+09:00")
        self.repo.save_reading("env-01", "temperature", 21.0, "C", "2026-12-20T10:00:00.000+09:00")
        deleted = self.repo.delete_readings_before("2026-11-21T00:00:00.000+09:00")
        self.assertEqual(deleted, 1)
        remaining = self.repo.readings("env-01")
        self.assertEqual(len(remaining), 1)
        self.assertAlmostEqual(remaining[0]["value"], 21.0)

    def test_mqtt_client_resubscribes_on_reconnect(self):
        from unittest.mock import MagicMock, patch
        from iot_gateway.mqtt_client import MqttClient

        fake_paho = MagicMock()
        with patch("iot_gateway.mqtt_client.mqtt.Client", return_value=fake_paho):
            client = MqttClient(client_id="test-sub")
            cb = MagicMock()
            client.subscribe("edgesentinel/sensor/+/data", cb, qos=1)
            fake_paho.subscribe.reset_mock()

            # Simulate reconnect via _on_connect(rc=0)
            client._on_connect(fake_paho, None, None, 0)
            fake_paho.subscribe.assert_called_once_with("edgesentinel/sensor/+/data", qos=1)


    def test_save_reading_db_failure_then_recovery(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)
        payload = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 45.0, "unit": "C", "ts": "2026-12-21T10:00:00+09:00",
        })

        with patch.object(self.repo, "_connect", side_effect=sqlite3.OperationalError("database is locked")):
            r_err = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        self.assertFalse(r_err["accepted"])
        self.assertEqual(r_err["reason"], "database_error")
        self.assertEqual(r_err["alerts"], [])
        self.assertEqual(ing.db_failed, 1)
        self.assertEqual(ing.saved, 0)
        self.assertEqual(ing.alerts_created, 0)
        self.assertEqual(ing.snapshot_status()["sensors"], {})

        # DB recovers -> same message succeeds and updates _sensors + alert
        r_ok = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        self.assertTrue(r_ok["accepted"])
        self.assertEqual(len(r_ok["alerts"]), 1)
        self.assertEqual(ing.saved, 1)
        self.assertIn("env-01", ing.snapshot_status()["sensors"])

    def test_inbox_persists_and_retries_after_db_error(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from iot_gateway.main import SensorInboxProcessor
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)
        proc = SensorInboxProcessor(self.repo, ing, wall_clock=lambda: fixed_dt)

        payload = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 24.5, "unit": "C", "ts": "2026-12-21T10:00:00+09:00",
        })
        proc.on_message("edgesentinel/sensor/env-01/data", payload)
        self.assertEqual(self.repo.inbox_count(), 1)
        self.assertEqual(proc.received, 1)

        # Simulate DB error during save_reading -> inbox row must remain
        with patch.object(self.repo, "save_reading", return_value="error"):
            proc.drain()
        self.assertEqual(self.repo.inbox_count(), 1)
        self.assertEqual(ing.db_failed, 1)

        # DB recovers -> drain processes and deletes inbox row
        proc.drain()
        self.assertEqual(self.repo.inbox_count(), 0)
        self.assertEqual(len(self.repo.readings("env-01")), 1)

    def test_inbox_put_failure_and_full_fallback_queue_drops_safely(self):
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from iot_gateway.main import SensorInboxProcessor
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)
        proc = SensorInboxProcessor(self.repo, ing, fallback_maxsize=2, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)

        payload = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 22.0, "unit": "C", "ts": "2026-12-21T10:00:00+09:00",
        })
        with patch.object(self.repo, "inbox_put", return_value=False):
            for _ in range(4):
                proc.on_message("edgesentinel/sensor/env-01/data", payload)
        self.assertEqual(proc.received, 4)
        self.assertEqual(proc.queue_dropped, 2)
        self.assertEqual(proc.fallback_queue.qsize(), 2)

        # If DB is still failing on drain, first item goes back to retry_deque without loss
        with patch.object(self.repo, "save_reading", return_value="error"):
            proc.drain()
        self.assertEqual(len(proc.retry_deque), 1)
        self.assertEqual(proc.fallback_queue.qsize(), 1)

        # When DB recovers, remaining 2 items drain cleanly
        proc.drain()
        self.assertEqual(len(proc.retry_deque), 0)
        self.assertEqual(proc.fallback_queue.qsize(), 0)


    def test_duplicate_reading_ignored_and_single_alert(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)
        payload = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 45.0, "unit": "C", "ts": "2026-12-21T10:00:00+09:00",
        })

        r1 = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        self.assertTrue(r1["accepted"])
        self.assertEqual(len(r1["alerts"]), 1)

        r2 = ing.handle_message("edgesentinel/sensor/env-01/data", payload)
        self.assertFalse(r2["accepted"])
        self.assertEqual(r2["reason"], "duplicate")
        self.assertEqual(r2["alerts"], [])
        self.assertEqual(ing.saved, 1)
        self.assertEqual(ing.duplicate, 1)
        self.assertEqual(ing.alerts_created, 1)
        self.assertEqual(len(self.repo.readings("env-01")), 1)

    def test_migrate_deduplicates_existing_readings_and_is_idempotent(self):
        from database.db import migrate

        dup_db = Path(self.tmp.name) / "dup_legacy.db"
        conn = sqlite3.connect(str(dup_db))
        conn.executescript(
            """
            CREATE TABLE events (
                event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, class_name TEXT NOT NULL,
                confidence REAL NOT NULL, bbox_json TEXT NOT NULL, camera_id TEXT NOT NULL,
                captured_at TEXT NOT NULL, inference_ms REAL, snapshot_path TEXT,
                status TEXT NOT NULL DEFAULT 'new', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                mqtt_published_at TEXT
            );
            CREATE TABLE sensor_readings (
                id INTEGER PRIMARY KEY AUTOINCREMENT, sensor_id TEXT NOT NULL, type TEXT NOT NULL,
                value REAL NOT NULL, unit TEXT, measured_at TEXT NOT NULL,
                received_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at)
            VALUES ('env-01', 'temperature', 24.0, 'C', '2026-12-21T10:00:00.000+09:00'),
                   ('env-01', 'temperature', 24.0, 'C', '2026-12-21T10:00:00.000+09:00'),
                   ('env-01', 'temperature', 25.0, 'C', '2026-12-21T10:01:00.000+09:00');
            """
        )
        conn.commit()
        migrate(conn)
        migrate(conn)  # idempotent second run
        rows = conn.execute("SELECT id, value FROM sensor_readings ORDER BY id").fetchall()
        indexes = {r[1] for r in conn.execute("PRAGMA index_list(sensor_readings)").fetchall()}
        conn.close()

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], 1)
        self.assertIn("ux_sensor_reading", indexes)
        self.assertIn("idx_sensor_measured", indexes)

    def test_restart_restores_sensors_and_marks_old_stale(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        now_dt = datetime(2026, 12, 21, 10, 5, 0, tzinfo=kst)
        # Insert two readings with explicit UTC received_at (10s ago vs 120s ago)
        fresh_utc = (now_dt - timedelta(seconds=10)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        old_utc = (now_dt - timedelta(seconds=120)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute(
                "INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("env-fresh", "temperature", 24.0, "C", "2026-12-21T10:04:50.000+09:00", fresh_utc),
            )
            conn.execute(
                "INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at, received_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("env-old", "temperature", 23.0, "C", "2026-12-21T10:03:00.000+09:00", old_utc),
            )

        restored = SensorIngestor(self.repo, self.cfg, clock=lambda: 500.0, wall_clock=lambda: now_dt)
        snap = restored.snapshot_status(received=0, queue_dropped=0, inbox_backlog=0)
        self.assertIn("env-fresh", snap["sensors"])
        self.assertIn("env-old", snap["sensors"])
        self.assertFalse(snap["sensors"]["env-fresh"]["stale"])
        self.assertTrue(snap["sensors"]["env-old"]["stale"])
        self.assertIn("stats", snap)
        for key in (
            "received", "saved", "rejected", "rejected_total",
            "duplicate", "db_failed", "queue_dropped", "alerts_created",
            "ts_replaced", "inbox_backlog",
        ):
            self.assertIn(key, snap["stats"])

    def test_check_sensors_gateway_stale(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.shm import write_json_atomic
        from system_monitor.diagnostics import check_sensors

        kst = timezone(timedelta(hours=9))
        shm_path = Path(self.tmp.name) / "sensors_old.json"
        write_json_atomic(
            shm_path,
            {
                "timestamp": "2026-12-21T10:00:00+09:00",
                "sensors": {"env-01": {"type": "temperature", "value": 24.0, "unit": "C", "stale": False}},
            },
        )
        # 89s later (< 60 + 30) -> still ok
        self.assertEqual(
            check_sensors(shm_path, stale_sec=60.0, grace_sec=30.0, now_dt=datetime(2026, 12, 21, 10, 1, 29, tzinfo=kst)),
            {"status": "ok", "count": 1},
        )
        # 91s later (> 60 + 30) -> gateway_stale
        self.assertEqual(
            check_sensors(shm_path, stale_sec=60.0, grace_sec=30.0, now_dt=datetime(2026, 12, 21, 10, 1, 31, tzinfo=kst)),
            {"status": "gateway_stale"},
        )

    def test_batched_delete_readings_before_preserves_recent(self):
        # 8 old readings (31 days ago) + 2 recent readings (1 day ago)
        for i in range(8):
            self.repo.save_reading("env-01", "temperature", 20.0 + i, "C", f"2026-11-20T10:00:0{i}.000+09:00")
        self.repo.save_reading("env-01", "temperature", 25.0, "C", "2026-12-20T10:00:00.000+09:00")
        self.repo.save_reading("env-02", "humidity", 55.0, "%", "2026-12-20T10:00:00.000+09:00")

        deleted = self.repo.delete_readings_before("2026-11-21T00:00:00.000+09:00", batch_size=3)
        self.assertEqual(deleted, 8)
        latest = self.repo.latest_readings()
        self.assertEqual(len(latest), 2)
        self.assertEqual({r["sensor_id"] for r in latest}, {"env-01", "env-02"})


    def test_millisecond_ts_distinct_and_second_precision_counter(self):
        from datetime import datetime, timedelta, timezone
        from iot_gateway.sensors import SensorIngestor

        kst = timezone(timedelta(hours=9))
        fixed_dt = datetime(2026, 12, 21, 10, 0, 0, tzinfo=kst)
        ing = SensorIngestor(self.repo, self.cfg, clock=lambda: 10.0, wall_clock=lambda: fixed_dt)

        # Two readings in the same second with different milliseconds -> both saved
        p1 = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 24.0, "unit": "C", "ts": "2026-12-21T10:00:00.100+09:00",
        })
        p2 = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 24.1, "unit": "C", "ts": "2026-12-21T10:00:00.200+09:00",
        })
        self.assertTrue(ing.handle_message("edgesentinel/sensor/env-01/data", p1)["accepted"])
        self.assertTrue(ing.handle_message("edgesentinel/sensor/env-01/data", p2)["accepted"])
        self.assertEqual(ing.saved, 2)
        self.assertEqual(ing.duplicate, 0)
        self.assertEqual(ing.ts_second_precision, 0)

        # Exact same ms ts -> duplicate
        r_dup = ing.handle_message("edgesentinel/sensor/env-01/data", p2)
        self.assertFalse(r_dup["accepted"])
        self.assertEqual(r_dup["reason"], "duplicate")
        self.assertEqual(ing.duplicate, 1)

        # Second-precision ts (no fractional part) -> accepted and increments ts_second_precision
        p_sec = json.dumps({
            "schema_version": 1, "sensor_id": "env-01", "type": "temperature",
            "value": 24.2, "unit": "C", "ts": "2026-12-21T10:00:01+09:00",
        })
        self.assertTrue(ing.handle_message("edgesentinel/sensor/env-01/data", p_sec)["accepted"])
        self.assertEqual(ing.ts_second_precision, 1)
        self.assertEqual(ing.snapshot_status()["stats"]["ts_second_precision"], 1)

    def test_migrate_skips_dedup_delete_when_unique_index_exists(self):
        from database.db import migrate

        db_file = Path(self.tmp.name) / "already_migrated.db"
        repo = EventRepository(db_file)
        repo.save_reading("env-01", "temperature", 24.0, "C", "2026-12-21T10:00:00.000+09:00")

        executed_sql = []
        conn = sqlite3.connect(str(db_file))
        conn.set_trace_callback(executed_sql.append)
        try:
            migrate(conn)
        finally:
            conn.set_trace_callback(None)
            conn.close()

        self.assertFalse(
            any("DELETE FROM sensor_readings" in sql for sql in executed_sql),
            f"Unexpected DELETE executed during migrate(): {executed_sql}",
        )


if __name__ == "__main__":
    unittest.main()
