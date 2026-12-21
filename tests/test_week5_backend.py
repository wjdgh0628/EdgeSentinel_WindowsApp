import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from database.db import init_db

KST = timezone(timedelta(hours=9))


def _insert_event(
    db_path: Path,
    event_id: str,
    captured_at: str,
    event_type: str = "person_detected",
    class_name: str = "person",
    source: str = "camera",
    snapshot_path=None,
    mqtt_published_at=None,
    uplink_forwarded_at=None,
    created_at: str = "2026-12-21 01:00:00",
):
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, "
            "captured_at, inference_ms, snapshot_path, status, created_at, mqtt_published_at, "
            "uplink_forwarded_at, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                event_type,
                class_name,
                0.91,
                "[10, 20, 100, 200]",
                "cam-01" if source == "camera" else "env-01",
                captured_at,
                42.5 if source == "camera" else None,
                snapshot_path,
                "new",
                created_at,
                mqtt_published_at,
                uplink_forwarded_at,
                source,
            ),
        )


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestWeek5Day2Backend(unittest.TestCase):
    def setUp(self):
        from backend.app import create_app
        from backend.settings import BackendSettings
        from system_monitor.system_status import ServiceChecker

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "data" / "edgesentinel.db"
        self.snap_dir = self.root / "data" / "events"
        self.shm_dir = self.root / "shm"
        self.snap_dir.mkdir(parents=True, exist_ok=True)
        self.shm_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)

        self.now = datetime(2026, 12, 21, 10, 0, 5, tzinfo=KST)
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
            "edgesentinel-backend": "inactive",
        }
        self.app = create_app(
            self.settings,
            service_checker=self.fake_checker,
            clock=lambda: self.now,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_1_events_cursor_pagination_five_items(self):
        for i in range(1, 6):
            _insert_event(self.db_path, f"e{i}", f"2026-12-21T10:00:0{i}.000+09:00")

        r1 = self.client.get("/api/events?limit=2")
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual([x["event_id"] for x in d1["items"]], ["e5", "e4"])
        self.assertIsNotNone(d1["next_before"])

        r2 = self.client.get("/api/events", params={"limit": 2, "before": d1["next_before"]})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual([x["event_id"] for x in d2["items"]], ["e3", "e2"])
        self.assertIsNotNone(d2["next_before"])

        r3 = self.client.get("/api/events", params={"limit": 2, "before": d2["next_before"]})
        self.assertEqual(r3.status_code, 200)
        d3 = r3.json()
        self.assertEqual([x["event_id"] for x in d3["items"]], ["e1"])
        self.assertIsNone(d3["next_before"])

    def test_2_same_captured_at_paginated_deterministically(self):
        ts = "2026-12-21T10:00:00.500+09:00"
        _insert_event(self.db_path, "ev-a", ts)
        _insert_event(self.db_path, "ev-b", ts)

        r1 = self.client.get("/api/events?limit=1")
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual([x["event_id"] for x in d1["items"]], ["ev-b"])

        r2 = self.client.get("/api/events", params={"limit": 1, "before": d1["next_before"]})
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual([x["event_id"] for x in d2["items"]], ["ev-a"])

    def test_3_event_filters(self):
        _insert_event(self.db_path, "e-cam-p", "2026-12-21T10:00:01.000+09:00", "person_detected", "person", "camera")
        _insert_event(self.db_path, "e-cam-c", "2026-12-21T10:00:02.000+09:00", "vehicle_detected", "car", "camera")
        _insert_event(self.db_path, "e-sen-t", "2026-12-21T10:00:03.000+09:00", "sensor_alert", "temperature", "sensor")

        self.assertEqual(
            [x["event_id"] for x in self.client.get("/api/events?event_type=vehicle_detected").json()["items"]],
            ["e-cam-c"],
        )
        self.assertEqual(
            [x["event_id"] for x in self.client.get("/api/events?class_name=person").json()["items"]],
            ["e-cam-p"],
        )
        self.assertEqual(
            [x["event_id"] for x in self.client.get("/api/events?source=sensor").json()["items"]],
            ["e-sen-t"],
        )

    def test_4_invalid_query_params(self):
        self.assertEqual(self.client.get("/api/events?limit=0").status_code, 422)
        self.assertEqual(self.client.get("/api/events?limit=1000").status_code, 422)
        self.assertEqual(self.client.get("/api/events?source=foo").status_code, 422)
        self.assertEqual(self.client.get("/api/events?before=badcursor").status_code, 400)
        self.assertEqual(self.client.get("/api/events?before=not-a-date|e1").status_code, 400)

    def test_5_event_detail_kst_flags_and_404(self):
        _insert_event(
            self.db_path,
            "e-det",
            "2026-12-21T10:00:01.123+09:00",
            mqtt_published_at="2026-12-21 01:00:02",
            uplink_forwarded_at="2026-12-21 01:00:05",
            created_at="2026-12-21 01:00:01",
        )
        r = self.client.get("/api/events/e-det")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["created_at"], "2026-12-21T10:00:01+09:00")
        self.assertEqual(d["mqtt_published_at"], "2026-12-21T10:00:02+09:00")
        self.assertEqual(d["uplink_forwarded_at"], "2026-12-21T10:00:05+09:00")
        self.assertTrue(d["published"])
        self.assertTrue(d["uplinked"])
        self.assertFalse(d["snapshot_available"])

        self.assertEqual(self.client.get("/api/events/nonexistent").status_code, 404)

    def test_6_snapshot_serving_and_path_traversal_protection(self):
        # Valid JPEG
        jpg_file = self.snap_dir / "valid.jpg"
        jpg_file.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF")
        _insert_event(self.db_path, "e-ok", "2026-12-21T10:00:01.000+09:00", snapshot_path="data/events/valid.jpg")
        _insert_event(self.db_path, "e-null", "2026-12-21T10:00:02.000+09:00", snapshot_path=None)
        _insert_event(self.db_path, "e-gone", "2026-12-21T10:00:03.000+09:00", snapshot_path="data/events/deleted.jpg")
        _insert_event(self.db_path, "e-trav", "2026-12-21T10:00:04.000+09:00", snapshot_path="../../etc/passwd")

        # Symlink pointing outside snapshot_dir
        outside = self.root / "secret.jpg"
        outside.write_bytes(b"\xff\xd8\xff\xe0SECRET")
        sym = self.snap_dir / "escape.jpg"
        os.symlink(outside, sym)
        _insert_event(self.db_path, "e-sym", "2026-12-21T10:00:05.000+09:00", snapshot_path="data/events/escape.jpg")

        r_ok = self.client.get("/api/events/e-ok/snapshot")
        self.assertEqual(r_ok.status_code, 200)
        self.assertEqual(r_ok.headers["content-type"], "image/jpeg")
        self.assertTrue(r_ok.content.startswith(b"\xff\xd8\xff"))
        self.assertTrue(self.client.get("/api/events/e-ok").json()["snapshot_available"])

        for eid in ("e-null", "e-gone", "e-trav", "e-sym", "no-such-id"):
            self.assertEqual(self.client.get(f"/api/events/{eid}/snapshot").status_code, 404, f"Expected 404 for {eid}")

    def test_7_read_only_db_never_modified_and_rejects_write(self):
        from backend.db import connect_ro

        _insert_event(self.db_path, "e1", "2026-12-21T10:00:01.000+09:00")
        mtime_before = self.db_path.stat().st_mtime_ns
        with sqlite3.connect(str(self.db_path)) as c:
            uv_before = c.execute("PRAGMA user_version").fetchone()[0]
            cnt_before = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        self.assertEqual(self.client.get("/api/health").status_code, 200)
        self.assertEqual(self.client.get("/api/events").status_code, 200)
        self.assertEqual(self.client.get("/api/events/e1").status_code, 200)

        self.assertEqual(self.db_path.stat().st_mtime_ns, mtime_before)
        with sqlite3.connect(str(self.db_path)) as c:
            self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], uv_before)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM events").fetchone()[0], cnt_before)

        # Direct write attempt via connect_ro must raise sqlite3.OperationalError
        with connect_ro(self.db_path) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("INSERT INTO sensor_inbox (topic, payload, received_at) VALUES ('a', 'b', 'c')")

    def test_8_status_fresh_stale_and_empty_shm(self):
        # 1) Fresh system_status.json -> served_from == "system_status"
        fresh_ts = (self.now - timedelta(seconds=5)).isoformat(timespec="seconds")
        (self.shm_dir / "system_status.json").write_text(
            json.dumps({"schema_version": 1, "device_id": "orangepi-01", "timestamp": fresh_ts, "overall": "ok", "warnings": [], "components": {}, "sources": {}}),
            encoding="utf-8",
        )
        r1 = self.client.get("/api/status")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["served_from"], "system_status")

        # 2) Stale system_status.json + fresh source files -> served_from == "sources" + monitor_not_writing
        stale_ts = (self.now - timedelta(seconds=60)).isoformat(timespec="seconds")
        (self.shm_dir / "system_status.json").write_text(
            json.dumps({"schema_version": 1, "timestamp": stale_ts, "overall": "ok"}),
            encoding="utf-8",
        )
        (self.shm_dir / "health.json").write_text(
            json.dumps({
                "timestamp": fresh_ts,
                "status": "ok",
                "ai_engine": "ok",
                "instance_id": "i1",
                "components": {
                    "npu": {"status": "ok"},
                    "camera": {"status": "ok"},
                    "disk": {"status": "ok", "percent": 20.0},
                    "mqtt": {"status": "ok", "connected": True},
                },
            }),
            encoding="utf-8",
        )
        r2 = self.client.get("/api/status")
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual(d2["served_from"], "sources")
        self.assertIn("monitor_not_writing", d2["warnings"])
        self.assertEqual(d2["overall"], "ok")

        # 3) All shm files missing -> 200, overall == "unknown"
        for f in self.shm_dir.iterdir():
            f.unlink()
        r3 = self.client.get("/api/status")
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["overall"], "unknown")
        self.assertEqual(r3.json()["served_from"], "sources")

    def test_9_missing_db_returns_503_on_events_and_200_on_health(self):
        self.db_path.unlink()
        r_ev = self.client.get("/api/events")
        self.assertEqual(r_ev.status_code, 503)

        r_hl = self.client.get("/api/health")
        self.assertEqual(r_hl.status_code, 200)
        self.assertEqual(r_hl.json()["status"], "ok")
        self.assertEqual(r_hl.json()["db"], "unavailable")


    def test_10_backend_import_does_not_load_paho(self):
        import subprocess
        import sys

        root_dir = str(Path(__file__).resolve().parents[1])
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import backend.app, sys; assert not any(m == 'paho' or m.startswith('paho.') for m in sys.modules)",
            ],
            cwd=root_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"paho was loaded by backend.app: {proc.stderr}")

    def test_11_unencoded_cursor_plus_sign_accepted(self):
        _insert_event(self.db_path, "e1", "2026-12-21T10:00:01.000+09:00")
        _insert_event(self.db_path, "e2", "2026-12-21T10:00:02.000+09:00")

        r1 = self.client.get("/api/events?limit=1")
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual([x["event_id"] for x in d1["items"]], ["e2"])
        raw_cursor = d1["next_before"]
        self.assertIn("+09:00", raw_cursor)

        # Pass raw cursor directly in URL without percent-encoding '+'
        r2 = self.client.get(f"/api/events?limit=1&before={raw_cursor}")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual([x["event_id"] for x in r2.json()["items"]], ["e1"])


    def test_12_parse_range_formats_and_errors(self):
        from backend.timeutil import InvalidRangeError, parse_range

        # Date only: from=00:00, to=next day 00:00
        f1, t1 = parse_range("2026-12-20", "2026-12-20", timedelta(hours=24), timedelta(days=31), self.now)
        self.assertEqual(f1, "2026-12-20T00:00:00.000+09:00")
        self.assertEqual(t1, "2026-12-21T00:00:00.000+09:00")

        # Naive ISO -> assumed KST; UTC offset -> converted to KST
        f2, t2 = parse_range("2026-12-21T09:00:00", "2026-12-21T01:00:00+00:00", timedelta(hours=1), timedelta(days=31), self.now)
        self.assertEqual(f2, "2026-12-21T09:00:00.000+09:00")
        self.assertEqual(t2, "2026-12-21T10:00:00.000+09:00")

        # Default span when both None
        fd, td = parse_range(None, None, timedelta(hours=1), timedelta(days=7), self.now)
        self.assertEqual(fd, "2026-12-21T09:00:05.000+09:00")
        self.assertEqual(td, "2026-12-21T10:00:05.000+09:00")

        # from >= to -> error
        with self.assertRaises(InvalidRangeError):
            parse_range("2026-12-21T10:00:00+09:00", "2026-12-21T10:00:00+09:00", timedelta(hours=1), timedelta(days=31), self.now)

        # > 31 days -> error
        with self.assertRaises(InvalidRangeError):
            parse_range("2026-11-01", "2026-12-21", timedelta(hours=1), timedelta(days=31), self.now)

    def test_13_events_range_half_open_boundaries(self):
        _insert_event(self.db_path, "e-in", "2026-12-21T09:00:00.000+09:00")
        _insert_event(self.db_path, "e-out", "2026-12-21T10:00:00.000+09:00")

        r = self.client.get(
            "/api/events",
            params={"from": "2026-12-21T09:00:00+09:00", "to": "2026-12-21T10:00:00+09:00"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["event_id"] for x in r.json()["items"]], ["e-in"])

    def test_14_event_types_aggregation(self):
        _insert_event(self.db_path, "e1", "2026-12-21T09:10:00.000+09:00", "person_detected", "person", "camera")
        _insert_event(self.db_path, "e2", "2026-12-21T09:20:00.000+09:00", "person_detected", "person", "camera")
        _insert_event(self.db_path, "e3", "2026-12-21T09:30:00.000+09:00", "sensor_alert", "temperature", "sensor")

        r = self.client.get("/api/events/types")
        self.assertEqual(r.status_code, 200)
        items = r.json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {"event_type": "person_detected", "class_name": "person", "source": "camera", "count": 2})
        self.assertEqual(items[1], {"event_type": "sensor_alert", "class_name": "temperature", "source": "sensor", "count": 1})

    def test_15_sensors_latest_uses_max_measured_at_and_shm_freshness(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            # First insert newer measured_at (id=1), then late-arriving older measured_at (id=2)
            conn.execute(
                "INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at, received_at) "
                "VALUES ('env-01', 'temperature', 25.5, 'C', '2026-12-21T10:00:00.000+09:00', '2026-12-21 01:00:00')"
            )
            conn.execute(
                "INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at, received_at) "
                "VALUES ('env-01', 'temperature', 19.0, 'C', '2026-12-21T09:50:00.000+09:00', '2026-12-21 01:00:02')"
            )

        # 1) No sensors.json -> stale: None
        r1 = self.client.get("/api/sensors")
        self.assertEqual(r1.status_code, 200)
        it1 = r1.json()["items"][0]
        self.assertAlmostEqual(it1["value"], 25.5)
        self.assertEqual(it1["measured_at"], "2026-12-21T10:00:00.000+09:00")
        self.assertEqual(it1["received_at"], "2026-12-21T10:00:00+09:00")
        self.assertIsNone(it1["stale"])

        # 2) Fresh sensors.json -> stale merged
        fresh_ts = (self.now - timedelta(seconds=5)).isoformat(timespec="seconds")
        (self.shm_dir / "sensors.json").write_text(
            json.dumps({
                "timestamp": fresh_ts,
                "sensors": {"env-01": {"stale": False, "last_seen": fresh_ts}},
            }),
            encoding="utf-8",
        )
        r2 = self.client.get("/api/sensors")
        self.assertFalse(r2.json()["items"][0]["stale"])
        self.assertEqual(r2.json()["items"][0]["last_seen"], fresh_ts)

        # 3) Stale sensors.json (> 90s) -> stale: None
        old_ts = (self.now - timedelta(seconds=120)).isoformat(timespec="seconds")
        (self.shm_dir / "sensors.json").write_text(
            json.dumps({"timestamp": old_ts, "sensors": {"env-01": {"stale": False, "last_seen": old_ts}}}),
            encoding="utf-8",
        )
        r3 = self.client.get("/api/sensors")
        self.assertIsNone(r3.json()["items"][0]["stale"])

    def test_16_sensor_readings_order_truncated_and_validation(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            for i in range(4):
                conn.execute(
                    "INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) "
                    "VALUES ('env-01', 'temperature', ?, 'C', ?)",
                    (20.0 + i, f"2026-12-21T09:30:0{i}.000+09:00"),
                )

        r = self.client.get("/api/sensors/env-01/readings", params={"limit": 2})
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["truncated"])
        self.assertEqual([x["value"] for x in d["items"]], [20.0, 21.0])

        # Invalid sensor_id -> 400
        self.assertEqual(self.client.get("/api/sensors/bad$id/readings").status_code, 400)
        # Nonexistent sensor -> 200 empty array
        r_empty = self.client.get("/api/sensors/no-such-sensor/readings")
        self.assertEqual(r_empty.status_code, 200)
        self.assertEqual(r_empty.json()["items"], [])

    def test_17_sensor_summary_buckets_and_limit(self):
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) VALUES ('env-01', 'temperature', 20.0, 'C', '2026-12-21T09:10:05.000+09:00')")
            conn.execute("INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) VALUES ('env-01', 'temperature', 24.0, 'C', '2026-12-21T09:10:45.000+09:00')")
            conn.execute("INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) VALUES ('env-01', 'temperature', 30.0, 'C', '2026-12-21T09:11:10.000+09:00')")

        r = self.client.get("/api/sensors/env-01/summary", params={"bucket": "1m"})
        self.assertEqual(r.status_code, 200)
        items = r.json()["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], {"start": "2026-12-21T09:10:00+09:00", "min": 20.0, "max": 24.0, "avg": 22.0, "count": 2})
        self.assertEqual(items[1], {"start": "2026-12-21T09:11:00+09:00", "min": 30.0, "max": 30.0, "avg": 30.0, "count": 1})

        # 7 days with 1m bucket = 10080 > 1500 -> 400
        r_too_many = self.client.get(
            "/api/sensors/env-01/summary",
            params={"from": "2026-12-15", "to": "2026-12-20", "bucket": "1m"},
        )
        self.assertEqual(r_too_many.status_code, 400)

    def test_18_daily_stats(self):
        _insert_event(self.db_path, "c1", "2026-12-21T08:00:00.000+09:00", "person_detected", "person", "camera", mqtt_published_at=None, uplink_forwarded_at=None)
        _insert_event(self.db_path, "c2", "2026-12-21T09:00:00.000+09:00", "vehicle_detected", "car", "camera", mqtt_published_at="2026-12-21 00:00:05", uplink_forwarded_at="2026-12-21 00:00:10")
        _insert_event(self.db_path, "s1", "2026-12-21T09:30:00.000+09:00", "sensor_alert", "temperature", "sensor", mqtt_published_at=None, uplink_forwarded_at=None)
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) VALUES ('env-01', 'temperature', 45.0, 'C', '2026-12-21T09:30:00.000+09:00')")

        r = self.client.get("/api/stats", params={"date": "2026-12-21"})
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["events_by_class"], {"person": 1, "car": 1, "temperature": 1})
        self.assertEqual(d["events_by_type"], {"person_detected": 1, "vehicle_detected": 1, "sensor_alert": 1})
        self.assertEqual(d["sensor_alerts"], 1)
        self.assertEqual(d["unpublished_count"], 1)  # camera only!
        self.assertEqual(d["uplink_backlog"], 2)     # c1 + s1
        self.assertEqual(d["readings_count"], 1)

    def test_19_migrate_creates_idx_events_type_idempotently(self):
        from database.db import migrate

        _insert_event(self.db_path, "keep1", "2026-12-21T08:00:00.000+09:00")
        conn = sqlite3.connect(str(self.db_path))
        migrate(conn)
        migrate(conn)
        indexes = [r[1] for r in conn.execute("PRAGMA index_list(events)").fetchall()]
        cnt = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        conn.close()
        self.assertEqual(indexes.count("idx_events_type"), 1)
        self.assertEqual(cnt, 1)

    def test_20_token_auth_startup_and_requests(self):
        from backend.app import create_app
        from backend.main import run_server
        from backend.settings import BackendSettings

        lan_settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            host="0.0.0.0",
            port=8000,
            shm_dir=self.shm_dir,
        )
        fake_runner = MagicMock()
        # No token -> exit 2
        self.assertEqual(run_server(lan_settings, environ={}, runner=fake_runner), 2)
        # 15-char token -> exit 2
        self.assertEqual(run_server(lan_settings, environ={"EDGESENTINEL_BACKEND_TOKEN": "a" * 15}, runner=fake_runner), 2)
        fake_runner.assert_not_called()

        # 16+ char token -> starts and protects /api/*
        secret = "s3cr3t-token-123456"
        self.assertEqual(run_server(lan_settings, environ={"EDGESENTINEL_BACKEND_TOKEN": secret}, runner=fake_runner), 0)
        fake_runner.assert_called_once()

        authed_app = create_app(lan_settings, service_checker=self.fake_checker, clock=lambda: self.now, auth_token=secret)
        authed_client = TestClient(authed_app)
        r_no = authed_client.get("/api/health")
        self.assertEqual(r_no.status_code, 401)
        self.assertEqual(r_no.headers.get("www-authenticate"), "Bearer")
        self.assertEqual(authed_client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code, 401)
        self.assertEqual(authed_client.get("/api/health", headers={"Authorization": f"Bearer {secret}"}).status_code, 200)

        # Localhost mode requires no header
        self.assertEqual(self.client.get("/api/health").status_code, 200)

    def test_21_read_only_db_preserved_across_new_endpoints(self):
        _insert_event(self.db_path, "e1", "2026-12-21T09:00:00.000+09:00")
        with sqlite3.connect(str(self.db_path)) as conn:
            conn.execute("INSERT INTO sensor_readings (sensor_id, type, value, unit, measured_at) VALUES ('env-01', 'temperature', 24.0, 'C', '2026-12-21T09:30:00.000+09:00')")
        mtime_before = self.db_path.stat().st_mtime_ns
        for url in ("/api/events/types", "/api/sensors", "/api/sensors/env-01/readings", "/api/sensors/env-01/summary", "/api/stats"):
            self.assertEqual(self.client.get(url).status_code, 200, f"Failed {url}")
        self.assertEqual(self.db_path.stat().st_mtime_ns, mtime_before)


    def test_22_auth_header_edge_cases_non_ascii_and_scheme(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        secret = "s3cr3t-token-123456"
        lan_settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            host="0.0.0.0",
            port=8000,
            shm_dir=self.shm_dir,
        )
        authed_app = create_app(lan_settings, service_checker=self.fake_checker, clock=lambda: self.now, auth_token=secret)
        client = TestClient(authed_app)

        # Non-ASCII token (latin-1) -> 401 (must not 500)
        import httpx
        r_non_ascii = client.get("/api/health", headers=httpx.Headers([(b"authorization", b"Bearer \xe9\xe9")]))
        self.assertEqual(r_non_ascii.status_code, 401)

        # Token without Bearer prefix -> 401
        r_no_scheme = client.get("/api/health", headers={"Authorization": secret})
        self.assertEqual(r_no_scheme.status_code, 401)

        # Lowercase 'bearer' with valid token -> 200
        r_lower = client.get("/api/health", headers={"Authorization": f"bearer {secret}"})
        self.assertEqual(r_lower.status_code, 200)


    def test_23_dashboard_root_and_static_accessible_even_with_token(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        r_root = self.client.get("/")
        self.assertEqual(r_root.status_code, 200)
        self.assertIn("text/html", r_root.headers.get("content-type", ""))

        r_static = self.client.get("/static/index.html")
        self.assertEqual(r_static.status_code, 200)

        # LAN token mode: / and /static must still return 200 without Authorization header
        lan_settings = BackendSettings(
            root=self.root,
            db_path=self.db_path,
            snapshot_dir=Path("data/events"),
            host="0.0.0.0",
            port=8000,
            shm_dir=self.shm_dir,
        )
        authed_app = create_app(lan_settings, service_checker=self.fake_checker, clock=lambda: self.now, auth_token="s3cr3t-token-123456")
        authed_client = TestClient(authed_app)
        self.assertEqual(authed_client.get("/").status_code, 200)
        self.assertEqual(authed_client.get("/static/index.html").status_code, 200)
        self.assertEqual(authed_client.get("/api/health").status_code, 401)

    def test_24_dashboard_html_has_no_external_urls_and_no_innerhtml(self):
        html_path = Path(__file__).resolve().parents[1] / "backend" / "static" / "index.html"
        src = html_path.read_text(encoding="utf-8")
        self.assertNotIn("http://", src)
        self.assertNotIn("https://", src)
        self.assertNotIn("innerHTML", src)


if __name__ == "__main__":
    unittest.main()
