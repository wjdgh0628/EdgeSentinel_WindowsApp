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


if __name__ == "__main__":
    unittest.main()
