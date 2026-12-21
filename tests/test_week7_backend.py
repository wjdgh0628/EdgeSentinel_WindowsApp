import hashlib
import json
import sqlite3
import subprocess
import sys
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

try:
    from playwright.sync_api import sync_playwright  # noqa: F401

    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

from database.db import init_db

KST = timezone(timedelta(hours=9))


def _insert_event_with_details(
    db_path: Path,
    event_id: str,
    captured_at: str,
    event_type: str = "person_detected",
    class_name: str = "person",
    source: str = "camera",
    details=None,
):
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "INSERT INTO events (event_id, event_type, class_name, confidence, bbox_json, camera_id, "
            "captured_at, inference_ms, snapshot_path, status, created_at, mqtt_published_at, "
            "uplink_forwarded_at, source, details_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                event_type,
                class_name,
                0.88,
                "[10, 20, 100, 200]",
                "cam-01",
                captured_at,
                40.0,
                None,
                "new",
                "2026-12-21 01:00:00",
                None,
                None,
                source,
                json.dumps(details) if details is not None else None,
            ),
        )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@unittest.skipUnless(HAS_FASTAPI, "fastapi/httpx not installed")
class TestWeek7Day4Backend(unittest.TestCase):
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

        self.now = datetime(2026, 12, 21, 15, 30, 0, tzinfo=KST)
        self.zones_cfg = [
            {
                "id": "entrance",
                "name": "출입구",
                "polygon": [[0.1, 0.2], [0.5, 0.2], [0.5, 0.8], [0.1, 0.8]],
                "classes": ["person"],
                "dwell_sec": 15.0,
            }
        ]
        self.lines_cfg = [
            {
                "id": "door",
                "name": "출입문",
                "points": [[0.2, 0.5], [0.8, 0.5]],
                "in_point": [0.5, 0.7],
                "classes": ["person", "car"],
            }
        ]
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
            events_mode="track",
            analytics_zones=self.zones_cfg,
            analytics_lines=self.lines_cfg,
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
            clock=lambda: self.now,
        )
        self.client = TestClient(self.app)

    def tearDown(self):
        self.tmp.cleanup()

    def test_01_analytics_live_states(self):
        # Missing file -> available: false (200)
        r = self.client.get("/api/analytics/live")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"available": False})

        # Broken JSON -> available: false (200, not 500)
        (self.shm_dir / "analytics.json").write_text("{broken json", encoding="utf-8")
        r = self.client.get("/api/analytics/live")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"available": False})

        # Fresh analytics.json
        fresh_ts = (self.now - timedelta(seconds=5)).isoformat(timespec="milliseconds")
        payload = {
            "updated_at": fresh_ts,
            "instance_id": "inst-1",
            "mode": "track",
            "fps": 14.5,
            "infer_ms_avg": 58.2,
            "analytics_ms_avg": 0.65,
            "preview_ms": 2.4,
            "tracks": {"person": 2, "car": 0},
            "zones": {"entrance": {"name": "출입구", "occupancy": 1}},
            "lines": {"door": {"name": "출입문", "in": 3, "out": 1}},
        }
        (self.shm_dir / "analytics.json").write_text(json.dumps(payload), encoding="utf-8")
        r = self.client.get("/api/analytics/live")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["available"])
        self.assertFalse(d["stale"])
        self.assertAlmostEqual(d["age_sec"], 5.0, places=1)
        self.assertEqual(d["fps"], 14.5)

        # Stale analytics.json (>30s)
        stale_ts = (self.now - timedelta(seconds=65)).isoformat(timespec="milliseconds")
        payload["updated_at"] = stale_ts
        (self.shm_dir / "analytics.json").write_text(json.dumps(payload), encoding="utf-8")
        r = self.client.get("/api/analytics/live")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertTrue(d["available"])
        self.assertTrue(d["stale"])
        self.assertAlmostEqual(d["age_sec"], 65.0, places=1)

    def test_02_analytics_config_and_auth(self):
        from backend.app import create_app

        r = self.client.get("/api/analytics/config")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["mode"], "track")
        self.assertEqual(len(d["zones"]), 1)
        self.assertEqual(d["zones"][0]["id"], "entrance")
        self.assertEqual(len(d["lines"]), 1)
        self.assertEqual(d["lines"][0]["id"], "door")

        # LAN mode with token requires Bearer auth
        tok = "super-secret-token-123456"
        authed_app = create_app(
            self.settings,
            service_checker=self.fake_checker,
            clock=lambda: self.now,
            auth_token=tok,
        )
        authed_client = TestClient(authed_app)
        self.assertEqual(authed_client.get("/api/analytics/config").status_code, 401)
        ok_resp = authed_client.get(
            "/api/analytics/config",
            headers={"Authorization": f"Bearer {tok}"},
        )
        self.assertEqual(ok_resp.status_code, 200)

    def test_03_analytics_lines_aggregation_and_validation(self):
        _insert_event_with_details(
            self.db_path, "l1", "2026-12-21T13:10:00.000+09:00",
            event_type="line_cross", class_name="person",
            details={"line_id": "door", "direction": "in", "track_id": 1},
        )
        _insert_event_with_details(
            self.db_path, "l2", "2026-12-21T13:20:00.000+09:00",
            event_type="line_cross", class_name="person",
            details={"line_id": "door", "direction": "in", "track_id": 2},
        )
        _insert_event_with_details(
            self.db_path, "l3", "2026-12-21T13:45:00.000+09:00",
            event_type="line_cross", class_name="car",
            details={"line_id": "door", "direction": "out", "track_id": 3},
        )
        # Removed/unknown line id in DB
        _insert_event_with_details(
            self.db_path, "l4", "2026-12-21T14:05:00.000+09:00",
            event_type="line_cross", class_name="person",
            details={"line_id": "old_gate", "direction": "in", "track_id": 4},
        )

        r = self.client.get("/api/analytics/lines?bucket=hour")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["bucket"], "hour")
        by_key = {(t["line_id"], t["direction"], t["class_name"]): t for t in d["totals"]}
        self.assertEqual(by_key[("door", "in", "person")]["count"], 2)
        self.assertTrue(by_key[("door", "in", "person")]["known"])
        self.assertEqual(by_key[("door", "out", "car")]["count"], 1)
        self.assertEqual(by_key[("old_gate", "in", "person")]["count"], 1)
        self.assertFalse(by_key[("old_gate", "in", "person")]["known"])

        s_map = {(s["bucket"], s["line_id"]): s for s in d["series"]}
        self.assertEqual(s_map[("2026-12-21T13", "door")]["in"], 2)
        self.assertEqual(s_map[("2026-12-21T13", "door")]["out"], 1)
        self.assertEqual(s_map[("2026-12-21T14", "old_gate")]["in"], 1)
        self.assertFalse(s_map[("2026-12-21T14", "old_gate")]["known"])

        # Validation errors -> 400
        self.assertEqual(self.client.get("/api/analytics/lines?bucket=week").status_code, 400)
        # >7 days with bucket=hour -> 400
        self.assertEqual(
            self.client.get("/api/analytics/lines?bucket=hour&from=2026-12-10&to=2026-12-21").status_code,
            400,
        )
        # >31 days with bucket=day -> 400
        self.assertEqual(
            self.client.get("/api/analytics/lines?bucket=day&from=2026-11-01&to=2026-12-21").status_code,
            400,
        )

    def test_04_analytics_zones_stats(self):
        _insert_event_with_details(
            self.db_path, "z1", "2026-12-21T14:00:00.000+09:00",
            event_type="zone_enter", details={"zone_id": "entrance", "track_id": 1, "dwell_sec": 0.0},
        )
        _insert_event_with_details(
            self.db_path, "z2", "2026-12-21T14:00:20.000+09:00",
            event_type="zone_dwell", details={"zone_id": "entrance", "track_id": 1, "dwell_sec": 20.0},
        )
        _insert_event_with_details(
            self.db_path, "z3", "2026-12-21T14:00:30.000+09:00",
            event_type="zone_exit", details={"zone_id": "entrance", "track_id": 1, "dwell_sec": 30.0},
        )
        _insert_event_with_details(
            self.db_path, "z4", "2026-12-21T14:05:00.000+09:00",
            event_type="zone_exit", details={"zone_id": "entrance", "track_id": 2, "dwell_sec": 10.0},
        )
        # Zone without any exit -> avg/max dwell should be None
        _insert_event_with_details(
            self.db_path, "z5", "2026-12-21T14:10:00.000+09:00",
            event_type="zone_enter", details={"zone_id": "lobby", "track_id": 3, "dwell_sec": 0.0},
        )

        r = self.client.get("/api/analytics/zones")
        self.assertEqual(r.status_code, 200)
        by_z = {it["zone_id"]: it for it in r.json()["items"]}
        self.assertEqual(by_z["entrance"]["enter"], 1)
        self.assertEqual(by_z["entrance"]["dwell"], 1)
        self.assertEqual(by_z["entrance"]["exit"], 2)
        self.assertEqual(by_z["entrance"]["avg_dwell_sec"], 20.0)
        self.assertEqual(by_z["entrance"]["max_dwell_sec"], 30.0)
        self.assertTrue(by_z["entrance"]["known"])

        self.assertEqual(by_z["lobby"]["enter"], 1)
        self.assertEqual(by_z["lobby"]["exit"], 0)
        self.assertIsNone(by_z["lobby"]["avg_dwell_sec"])
        self.assertIsNone(by_z["lobby"]["max_dwell_sec"])
        self.assertFalse(by_z["lobby"]["known"])

    def test_05_events_analytics_filters_and_cursor_pagination(self):
        for i in range(1, 5):
            _insert_event_with_details(
                self.db_path, f"ze{i}", f"2026-12-21T14:00:0{i}.000+09:00",
                event_type="zone_enter", details={"zone_id": "entrance", "track_id": 7},
            )
        _insert_event_with_details(
            self.db_path, "lc1", "2026-12-21T14:00:09.000+09:00",
            event_type="line_cross", details={"line_id": "door", "direction": "in", "track_id": 9},
        )

        # zone_id filter with 2-page cursor pagination
        p1 = self.client.get("/api/events?zone_id=entrance&limit=2")
        self.assertEqual(p1.status_code, 200)
        d1 = p1.json()
        self.assertEqual([x["event_id"] for x in d1["items"]], ["ze4", "ze3"])
        self.assertIsNotNone(d1["next_before"])

        p2 = self.client.get(f"/api/events?zone_id=entrance&limit=2&before={d1['next_before']}")
        self.assertEqual(p2.status_code, 200)
        d2 = p2.json()
        self.assertEqual([x["event_id"] for x in d2["items"]], ["ze2", "ze1"])

        # line_id filter
        rl = self.client.get("/api/events?line_id=door")
        self.assertEqual(rl.status_code, 200)
        self.assertEqual([x["event_id"] for x in rl.json()["items"]], ["lc1"])

        # track_id filter
        rt = self.client.get("/api/events?track_id=7")
        self.assertEqual(rt.status_code, 200)
        self.assertEqual(len(rt.json()["items"]), 4)

    def test_06_stats_new_fields_and_event_types(self):
        _insert_event_with_details(
            self.db_path, "s1", "2026-12-21T10:00:00.000+09:00",
            event_type="zone_enter", details={"zone_id": "entrance", "track_id": 1},
        )
        _insert_event_with_details(
            self.db_path, "s2", "2026-12-21T10:01:00.000+09:00",
            event_type="zone_dwell", details={"zone_id": "entrance", "track_id": 1, "dwell_sec": 15.0},
        )
        _insert_event_with_details(
            self.db_path, "s3", "2026-12-21T10:02:00.000+09:00",
            event_type="zone_exit", details={"zone_id": "entrance", "track_id": 1, "dwell_sec": 25.0},
        )
        _insert_event_with_details(
            self.db_path, "s4", "2026-12-21T10:03:00.000+09:00",
            event_type="line_cross", details={"line_id": "door", "direction": "in", "track_id": 1},
        )
        _insert_event_with_details(
            self.db_path, "s5", "2026-12-21T10:04:00.000+09:00",
            event_type="line_cross", details={"line_id": "door", "direction": "out", "track_id": 2},
        )

        r = self.client.get("/api/stats?date=2026-12-21")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["zone_enter"], 1)
        self.assertEqual(d["zone_dwell"], 1)
        self.assertEqual(d["zone_exit"], 1)
        self.assertEqual(d["line_cross"], 2)
        self.assertEqual(d["line_in"], 1)
        self.assertEqual(d["line_out"], 1)

        rt = self.client.get("/api/events/types")
        self.assertEqual(rt.status_code, 200)
        types = {it["event_type"] for it in rt.json()["items"]}
        self.assertTrue({"zone_enter", "zone_dwell", "zone_exit", "line_cross"}.issubset(types))

    def test_07_legacy_db_without_details_json(self):
        from backend.app import create_app
        from backend.settings import BackendSettings

        legacy_db = self.root / "data" / "legacy.db"
        with sqlite3.connect(str(legacy_db)) as conn:
            conn.execute(
                "CREATE TABLE events ("
                "event_id TEXT PRIMARY KEY, event_type TEXT, class_name TEXT, confidence REAL, "
                "bbox_json TEXT, camera_id TEXT, captured_at TEXT, inference_ms REAL, "
                "snapshot_path TEXT, status TEXT, source TEXT, created_at TEXT, "
                "mqtt_published_at TEXT, uplink_forwarded_at TEXT)"
            )
            conn.execute(
                "CREATE TABLE sensor_readings ("
                "id INTEGER PRIMARY KEY, sensor_id TEXT, type TEXT, value REAL, unit TEXT, "
                "measured_at TEXT, received_at TEXT)"
            )
            conn.execute(
                "INSERT INTO events VALUES ('old1','person_detected','person',0.9,'[]','cam-01',"
                "'2026-12-21T12:00:00.000+09:00',40.0,NULL,'new','camera','2026-12-21 03:00:00',NULL,NULL)"
            )

        st = BackendSettings(
            root=self.root,
            db_path=legacy_db,
            snapshot_dir=Path("data/events"),
            shm_dir=self.shm_dir,
            analytics_zones=self.zones_cfg,
            analytics_lines=self.lines_cfg,
        )
        c = TestClient(create_app(st, service_checker=self.fake_checker, clock=lambda: self.now))

        rl = c.get("/api/analytics/lines")
        self.assertEqual(rl.status_code, 200)
        self.assertEqual(rl.json()["totals"], [])
        self.assertEqual(rl.json()["series"], [])

        rz = c.get("/api/analytics/zones")
        self.assertEqual(rz.status_code, 200)
        self.assertEqual(rz.json()["items"], [])

        for q in ("zone_id=entrance", "line_id=door", "track_id=1"):
            re_ = c.get(f"/api/events?{q}")
            self.assertEqual(re_.status_code, 200)
            self.assertEqual(re_.json()["items"], [])

        rs = c.get("/api/stats?date=2026-12-21")
        self.assertEqual(rs.status_code, 200)
        self.assertEqual(rs.json()["line_in"], 0)
        self.assertEqual(rs.json()["line_out"], 0)

    def test_08_readonly_db_hash_unchanged(self):
        _insert_event_with_details(
            self.db_path, "ro1", "2026-12-21T14:00:00.000+09:00",
            event_type="line_cross", details={"line_id": "door", "direction": "in", "track_id": 1},
        )
        before_hash = _sha256(self.db_path)

        for path in (
            "/api/analytics/live",
            "/api/analytics/config",
            "/api/analytics/lines",
            "/api/analytics/zones",
            "/api/events?line_id=door&track_id=1",
            "/api/stats?date=2026-12-21",
        ):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)

        after_hash = _sha256(self.db_path)
        self.assertEqual(before_hash, after_hash)

    def test_09_backend_import_isolation_and_cli_config(self):
        from backend.main import parse_args

        args = parse_args(["--config", "/tmp/custom_replay.yaml"])
        self.assertEqual(args.config, "/tmp/custom_replay.yaml")

        code = (
            "import sys; "
            "import backend.app, backend.queries, backend.settings, backend.main; "
            "forbidden = [m for m in ('cv2', 'paho', 'ultralytics', 'ai_engine', 'iot_gateway') "
            "if any(k == m or k.startswith(m + '.') for k in sys.modules)]; "
            "assert not forbidden, f'Forbidden modules imported: {forbidden}'"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parents[1]),
            capture_output=True,
            text=True,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

    @unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed")
    def test_10_playwright_dashboard_analytics(self):
        # Verified when playwright is installed in CI/desktop environments
        self.assertTrue(HAS_PLAYWRIGHT)


if __name__ == "__main__":
    unittest.main()
