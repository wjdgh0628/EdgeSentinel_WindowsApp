import ast
import json
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

from system_monitor.system_status import (
    VALID_STATUSES,
    ServiceChecker,
    build_system_status,
    read_shm_sources,
)

KST = timezone(timedelta(hours=9))


def _make_valid_sources(now_dt: datetime):
    ts = now_dt.isoformat(timespec="seconds")
    return {
        "health": {
            "timestamp": ts,
            "monitor": "online",
            "status": "ok",
            "ai_engine": "ok",
            "instance_id": "abc123def456",
            "components": {
                "npu": {"status": "ok", "device_present": True, "cli_ok": True, "detail": "DX-M1 ready"},
                "camera": {"status": "ok", "device": "/dev/video0", "present": True, "frames_fresh": True},
                "disk": {"status": "ok", "percent": 31.2},
                "mqtt": {"status": "ok", "connected": True},
                "sensors": {"status": "ok", "count": 1},
            },
        },
        "gateway_status": {
            "timestamp": ts,
            "status": "online",
            "broker_connected": True,
            "unpublished_count": 0,
            "spool_count": 0,
            "last_published_at": ts,
            "uplink_enabled": True,
            "uplink_connected": True,
            "uplink_backlog": 0,
            "last_uplinked_at": ts,
        },
        "uplink": {
            "timestamp": ts,
            "uplink_enabled": True,
            "uplink_connected": True,
            "uplink_backlog": 0,
            "last_uplinked_at": ts,
            "inflight": 0,
        },
        "sensors": {
            "timestamp": ts,
            "sensors": {
                "env-01": {
                    "type": "temperature",
                    "value": 24.3,
                    "unit": "C",
                    "measured_at": ts,
                    "last_seen": ts,
                    "stale": False,
                }
            },
            "stats": {
                "received": 10,
                "saved": 10,
                "rejected": {},
                "rejected_total": 0,
                "duplicate": 0,
                "db_failed": 0,
                "queue_dropped": 0,
                "alerts_created": 0,
                "ts_replaced": 0,
                "ts_second_precision": 0,
                "inbox_backlog": 0,
            },
        },
    }


def _make_services_ok():
    return {
        "edgesentinel-ai": "active",
        "edgesentinel-monitor": "active",
        "edgesentinel-recovery": "active",
        "edgesentinel-gateway": "active",
        "edgesentinel-backend": "active",
    }


class TestWeek5Day1SystemStatus(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 21, 10, 0, 5, tzinfo=KST)

    def test_1_all_sources_ok(self):
        sources = _make_valid_sources(self.now - timedelta(seconds=2))
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res["schema_version"], 1)
        self.assertEqual(res["device_id"], "orangepi-01")
        self.assertEqual(res["overall"], "ok")
        self.assertEqual(res["warnings"], [])
        self.assertEqual(res["components"]["ai_engine"]["status"], "ok")
        self.assertEqual(res["components"]["npu"]["status"], "ok")
        self.assertEqual(res["components"]["camera"]["status"], "ok")
        self.assertEqual(res["components"]["mqtt"], {"status": "ok", "broker_connected": True})
        self.assertEqual(res["components"]["uplink"]["status"], "connected")
        self.assertEqual(res["components"]["sensors"]["status"], "ok")
        self.assertEqual(res["components"]["sensors"]["count"], 1)
        self.assertEqual(res["components"]["storage"]["disk_percent"], 31.2)
        self.assertEqual(res["components"]["services"]["status"], "ok")
        for comp in res["components"].values():
            self.assertIn(comp["status"], VALID_STATUSES)

    def test_2_missing_health_sets_overall_unknown(self):
        sources = _make_valid_sources(self.now)
        sources["health"] = None
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res["overall"], "unknown")
        self.assertTrue(res["sources"]["health"]["missing"])
        for key in ("ai_engine", "npu", "camera"):
            self.assertEqual(res["components"][key]["status"], "unknown")
            self.assertEqual(res["components"][key]["reason"], "source_missing")

    def test_3_stale_health_sets_overall_unknown_and_warning(self):
        sources = _make_valid_sources(self.now)
        sources["health"]["timestamp"] = (self.now - timedelta(seconds=40)).isoformat(timespec="seconds")
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01", stale_sec=30.0)
        self.assertEqual(res["overall"], "unknown")
        self.assertTrue(res["sources"]["health"]["stale"])
        self.assertIn("source_stale:health", res["warnings"])
        self.assertEqual(res["components"]["ai_engine"]["reason"], "source_stale")

    def test_4_uplink_disabled_and_disconnected_do_not_change_overall(self):
        # disabled -> no warning
        sources = _make_valid_sources(self.now)
        sources["uplink"]["uplink_enabled"] = False
        sources["uplink"]["uplink_connected"] = False
        res_dis = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res_dis["components"]["uplink"]["status"], "disabled")
        self.assertEqual(res_dis["warnings"], [])
        self.assertEqual(res_dis["overall"], "ok")

        # enabled + disconnected -> warning only, overall stays ok
        sources["uplink"]["uplink_enabled"] = True
        sources["uplink"]["uplink_connected"] = False
        res_dc = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res_dc["components"]["uplink"]["status"], "disconnected")
        self.assertIn("uplink_disconnected", res_dc["warnings"])
        self.assertEqual(res_dc["overall"], "ok")

    def test_5_stale_sensor_adds_warning_without_changing_overall(self):
        sources = _make_valid_sources(self.now)
        sources["sensors"]["sensors"]["env-01"]["stale"] = True
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res["components"]["sensors"]["status"], "stale")
        self.assertEqual(res["components"]["sensors"]["stale"], ["env-01"])
        self.assertIn("sensors_stale", res["warnings"])
        self.assertEqual(res["overall"], "ok")

    def test_6_sensor_stats_warnings(self):
        sources = _make_valid_sources(self.now)
        sources["sensors"]["stats"]["db_failed"] = 1
        sources["sensors"]["stats"]["queue_dropped"] = 2
        sources["sensors"]["stats"]["inbox_backlog"] = 3
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertIn("sensor_db_failed", res["warnings"])
        self.assertIn("sensor_queue_dropped", res["warnings"])
        self.assertIn("sensor_inbox_backlog", res["warnings"])
        self.assertEqual(res["overall"], "ok")

    def test_7_corrupt_json_returns_none_without_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p / "health.json").write_text("{corrupt", encoding="utf-8")
            (p / "uplink.json").write_text("[]", encoding="utf-8")
            res = read_shm_sources(p)
            self.assertIsNone(res["health"])
            self.assertIsNone(res["uplink"])
            self.assertIsNone(res["gateway_status"])
            self.assertIsNone(res["sensors"])

    def test_8_service_checker_cache_missing_and_warnings(self):
        now = 100.0
        proc = subprocess.CompletedProcess(
            args=["systemctl"],
            returncode=3,
            stdout="active\nactive\nactive\nactive\ninactive\n",
            stderr="",
        )
        runner = MagicMock(return_value=proc)
        checker = ServiceChecker(interval_sec=30.0, runner=runner, clock=lambda: now)

        s1 = checker.check()
        now = 120.0
        s2 = checker.check()
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(s1, s2)
        self.assertEqual(s1["edgesentinel-backend"], "inactive")

        # After 30s -> runner called again
        now = 131.0
        checker.check()
        self.assertEqual(runner.call_count, 2)

        # FileNotFoundError -> None
        checker_missing = ServiceChecker(runner=MagicMock(side_effect=FileNotFoundError("no systemctl")))
        self.assertIsNone(checker_missing.check())

        # backend inactive -> no warning; ai failed -> services degraded + warning
        sources = _make_valid_sources(self.now)
        res_ok = build_system_status(sources, s1, self.now, "orangepi-01")
        self.assertEqual(res_ok["components"]["services"]["status"], "ok")
        self.assertIn("service_inactive:edgesentinel-backend", res_ok["warnings"])

        svcs_failed = dict(s1)
        svcs_failed["edgesentinel-ai"] = "failed"
        res_fail = build_system_status(sources, svcs_failed, self.now, "orangepi-01")
        self.assertEqual(res_fail["components"]["services"]["status"], "degraded")
        self.assertIn("service_inactive:edgesentinel-ai", res_fail["warnings"])

    def test_9_system_status_module_has_no_heavy_imports(self):
        mod_path = Path(__file__).resolve().parents[1] / "system_monitor" / "system_status.py"
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for forbidden in ("yaml", "paho", "cv2", "ultralytics", "numpy"):
            self.assertNotIn(forbidden, imported)


    def test_10_npu_error_camera_missing_and_raw_status_preserved(self):
        sources = _make_valid_sources(self.now)
        sources["health"]["status"] = "degraded"
        sources["health"]["components"]["npu"]["status"] = "error"
        sources["health"]["components"]["camera"]["status"] = "missing"
        res = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res["overall"], "degraded")
        self.assertEqual(res["components"]["npu"]["status"], "error")
        self.assertEqual(res["components"]["camera"]["status"], "missing")
        self.assertNotIn("raw_status", res["components"]["npu"])

        # Unknown/unexpected status is normalized to unknown while preserving raw_status
        sources["health"]["components"]["npu"]["status"] = "weird"
        res_weird = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res_weird["components"]["npu"]["status"], "unknown")
        self.assertEqual(res_weird["components"]["npu"]["raw_status"], "weird")

    def test_11_service_checker_caches_failure_for_interval(self):
        now = 100.0
        runner = MagicMock(side_effect=subprocess.TimeoutExpired(cmd=["systemctl"], timeout=3))
        checker = ServiceChecker(interval_sec=30.0, runner=runner, clock=lambda: now)

        self.assertIsNone(checker.check())
        self.assertEqual(runner.call_count, 1)

        # Within 30s -> cached None, no second subprocess call
        now = 120.0
        self.assertIsNone(checker.check())
        self.assertEqual(runner.call_count, 1)

        # After 30s -> retried
        now = 131.0
        self.assertIsNone(checker.check())
        self.assertEqual(runner.call_count, 2)


    def test_12_uplink_backlog_high_warns_only_when_enabled(self):
        sources = _make_valid_sources(self.now)
        sources["uplink"] = {"timestamp": self.now.isoformat(timespec="seconds"), "uplink_enabled": False}
        sources["gateway_status"]["uplink_backlog"] = 1404
        res_dis = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res_dis["components"]["uplink"]["status"], "disabled")
        self.assertEqual(res_dis["components"]["uplink"]["backlog"], 1404)
        self.assertNotIn("uplink_backlog_high", res_dis["warnings"])

        sources["uplink"] = {
            "timestamp": self.now.isoformat(timespec="seconds"),
            "uplink_enabled": True,
            "uplink_connected": True,
            "uplink_backlog": 150,
            "inflight": 0,
        }
        res_en = build_system_status(sources, _make_services_ok(), self.now, "orangepi-01")
        self.assertEqual(res_en["components"]["uplink"]["status"], "connected")
        self.assertIn("uplink_backlog_high", res_en["warnings"])


if __name__ == "__main__":
    unittest.main()
