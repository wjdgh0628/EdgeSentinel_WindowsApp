"""Unit tests for the Week 8 demos and documentation (no NPU, camera, network, or real signals)."""

import contextlib
import io
import json
import re
import signal
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import unquote

import cv2
import numpy as np
import yaml

try:
    from fastapi.testclient import TestClient

    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

from ai_engine.replay import run_replay
from scripts import demo, demo_device

ROOT = Path(__file__).resolve().parents[1]


def _make_video(path: Path, frames: int = 15) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 15.0, (64, 36))
    for _ in range(frames):
        writer.write(np.zeros((36, 64, 3), dtype=np.uint8))
    writer.release()
    return path


def _records(frames: int = 15):
    det = {"class_name": "person", "confidence": 0.9, "bbox": [20.0, 8.0, 32.0, 30.0]}
    return [{"i": i, "t": i / 15.0, "w": 64, "h": 36, "dets": [dict(det)]} for i in range(frames)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_main(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = demo.main(argv)
    return code, out.getvalue(), err.getvalue()


class TestDemo(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.dir = Path(td.name)

    def test_01_recorded_detector(self):
        recs = _records(2)
        recs[1]["dets"] = [{"class_name": "car", "confidence": 0.8, "bbox": [1.0, 2.0, 3.0, 4.0]}]
        det = demo.RecordedDetector(recs)
        first = det.detect(None)
        self.assertEqual(first[0]["class_name"], "person")
        first[0]["class_name"] = "changed"
        first[0]["bbox"][0] = -1.0
        self.assertEqual(recs[0]["dets"][0]["class_name"], "person")
        self.assertEqual(recs[0]["dets"][0]["bbox"][0], 20.0)
        self.assertEqual(det.detect(None)[0]["class_name"], "car")
        self.assertEqual(det.detect(None), [])
        self.assertEqual(det.last_inference_ms, 0.0)

    def test_02_exit_when_done_removes_work_dir(self):
        video = _make_video(self.dir / "clip.mp4")
        dets = self.dir / "dets.jsonl"
        dets.write_text("\n".join(json.dumps(r) for r in _records()), encoding="utf-8")
        tmp_root = self.dir / "tmp"
        tmp_root.mkdir()
        with patch.object(tempfile, "tempdir", str(tmp_root)), patch.object(
            demo, "run_replay", wraps=run_replay
        ) as replay:
            code, out, err = _run_main(
                ["--video", str(video), "--dets", str(dets), "--port", str(_free_port()), "--exit-when-done"]
            )
        self.assertEqual(code, 0, err)
        work_dir = replay.call_args.args[1]
        self.assertEqual(work_dir.parent, tmp_root.resolve())
        self.assertEqual(list(tmp_root.iterdir()), [])
        self.assertIn("person_detected 1", out)

    @unittest.skipUnless(HAS_FASTAPI, "fastapi not installed")
    def test_03_snapshot_served_from_work_dir(self):
        video = _make_video(self.dir / "clip.mp4")
        cfg = yaml.safe_load(demo.DEFAULT_CONFIG.read_text(encoding="utf-8"))
        work = (self.dir / "work").resolve()
        run_replay(video, work, cfg, demo.RecordedDetector(_records()))
        with TestClient(demo.build_app(demo.DEFAULT_CONFIG, work, 8010)) as client:
            items = client.get("/api/events", params={"event_type": "person_detected"}).json()["items"]
            self.assertEqual(len(items), 1)
            resp = client.get(f"/api/events/{items[0]['event_id']}/snapshot")
            services = client.get("/api/status").json()["components"]["services"]
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers["content-type"], "image/jpeg")
        self.assertEqual(services, {"status": "unknown"})

    def test_04_missing_video_and_bad_hash(self):
        video = self.dir / "clips" / "vtest.avi"
        argv = ["--video", str(video), "--port", str(_free_port())]
        with patch.object(demo.urllib.request, "urlopen") as urlopen:
            code, _, err = _run_main(argv)
            self.assertEqual(code, 2)
            self.assertIn("--download", err)
            urlopen.assert_not_called()

            urlopen.return_value = io.BytesIO(b"not the clip")
            code, _, err = _run_main(argv + ["--download"])
        self.assertEqual(code, 2)
        self.assertIn("SHA-256", err)
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(list(video.parent.iterdir()), [])

    def test_05_port_in_use(self):
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            port = busy.getsockname()[1]
            code, _, err = _run_main(["--port", str(port)])
        self.assertEqual(code, 2)
        self.assertIn(str(port), err)

    def test_06_dashboard_event_labels(self):
        html = (ROOT / "backend" / "static" / "index.html").read_text(encoding="utf-8")
        table = re.search(r"EVENT_TYPE_LABELS = \{(.*?)\};", html, re.S).group(1)
        for key, label in {
            "person_detected": "사람 감지",
            "vehicle_detected": "차량 감지",
            "object_detected": "물체 감지",
            "sensor_alert": "센서 알림",
            "sensor_alert_cleared": "센서 알림 해제",
        }.items():
            self.assertIn(f'{key}: "{label}"', table)
        self.assertNotIn("innerHTML", html)
        self.assertNotRegex(html, r"https?://(?!127\.0\.0\.1|localhost)")


class FakeDevice:
    """AI process, systemd and heartbeat stand-in driven by a fake clock."""

    def __init__(self, recover_at=None, heartbeat_pid=100, exit_at=None):
        self.now = 0.0
        self.recover_at = recover_at
        self.exit_at = recover_at if exit_at is None else exit_at
        self.heartbeat_pid = heartbeat_pid
        self.signals = []

    def _past(self, t):
        return t is not None and self.now >= t

    def read_hb(self):
        if self._past(self.recover_at):
            frames = int(self.now - self.recover_at)
            return {"pid": 200, "instance_id": "new", "phase": "running", "frames": frames}
        return {"pid": self.heartbeat_pid, "instance_id": "old", "phase": "running", "frames": 5000}

    def run(self, scene, result):
        demo_device.run_recovery_scene(
            scene,
            result,
            kill_fn=lambda pid, sig: self.signals.append((pid, sig)),
            read_hb=self.read_hb,
            get_pid=lambda unit: 100,
            get_start=lambda pid: None if self._past(self.exit_at) else "start-100",
            clock=lambda: self.now,
            sleep=self.sleep,
        )

    def sleep(self, sec):
        self.now += sec


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "POSIX signals required")
class TestDemoDevice(unittest.TestCase):
    def setUp(self):
        for stream in (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            stream.__enter__()
            self.addCleanup(stream.__exit__, None, None, None)

    def test_07_pid_mismatch_sends_nothing(self):
        dev = FakeDevice(heartbeat_pid=999)
        with self.assertRaises(demo_device.PrecheckError):
            dev.run("kill", {})
        self.assertEqual(dev.signals, [])

    def test_08_without_yes_sends_nothing(self):
        with patch.object(demo_device, "device_problems") as check, patch.object(demo_device.os, "kill") as kill:
            self.assertEqual(demo_device.main(["kill"]), 0)
            self.assertEqual(demo_device.main(["stall"]), 0)
        check.assert_not_called()
        kill.assert_not_called()

    def test_09_precheck_failure_exits_2(self):
        with patch.object(demo_device, "run_recovery_scene") as run, patch.object(
            demo_device, "device_problems", return_value=["edgesentinel-gateway: failed"]
        ):
            self.assertEqual(demo_device.main(["kill", "--yes"]), 2)
        with patch.object(demo_device, "run_recovery_scene") as run_stall, patch.object(
            demo_device, "device_problems", return_value=[]
        ), patch.object(demo_device, "recovery_kill_enabled", return_value=False):
            self.assertEqual(demo_device.main(["stall", "--yes"]), 2)
        run.assert_not_called()
        run_stall.assert_not_called()

    def test_10_stall_timeout_resumes_once(self):
        dev = FakeDevice()
        result = {}
        with self.assertRaises(demo_device.SceneError):
            dev.run("stall", result)
        self.assertEqual(dev.signals, [(100, signal.SIGSTOP), (100, signal.SIGCONT)])
        self.assertTrue(result["sigcont_sent"])
        self.assertGreaterEqual(dev.now, 150.0)

    def test_11_stall_interrupt_resumes(self):
        dev = FakeDevice()

        def interrupt(sec):
            raise KeyboardInterrupt

        dev.sleep = interrupt
        with self.assertRaises(KeyboardInterrupt):
            dev.run("stall", {})
        self.assertEqual(dev.signals, [(100, signal.SIGSTOP), (100, signal.SIGCONT)])

    def test_12_no_resume_after_replacement(self):
        dev = FakeDevice(exit_at=33.0)  # old process gone, but the new one never comes up
        with self.assertRaises(demo_device.SceneError):
            dev.run("stall", {})
        self.assertEqual(dev.signals, [(100, signal.SIGSTOP)])

    def test_13_step_times(self):
        dev = FakeDevice(recover_at=41.0, exit_at=33.0)
        result = {}
        dev.run("stall", result)
        self.assertEqual(dev.signals, [(100, signal.SIGSTOP)])
        self.assertEqual(list(result["steps"]), ["signal_sent", "old_exited", "new_instance", "frames_increasing"])
        for key, expected in {"signal_sent": 0.0, "old_exited": 33.0, "new_instance": 41.0, "frames_increasing": 42.0}.items():
            self.assertAlmostEqual(result["steps"][key], expected, delta=0.3)
        self.assertEqual(result["after"], {"pid": 200, "instance_id": "new"})

    def _sensor(self, alerts):
        dev = FakeDevice()
        sim = MagicMock()
        sim.poll.side_effect = lambda: 0 if dev.now >= 7 else None
        result = {}

        def count(sensor_id):
            self.assertRegex(sensor_id, r"^demo-[0-9-]{1,27}$")
            out = {}
            if dev.now >= 2:
                out["sensor_alert"] = alerts
            if dev.now >= 6:
                out["sensor_alert_cleared"] = 1
            return out

        demo_device.run_sensor_scene(
            result, start_sim=lambda sid: sim, count_events=count, clock=lambda: dev.now, sleep=dev.sleep
        )
        return result

    def test_14_sensor_scene(self):
        steps = self._sensor(alerts=1)["steps"]
        self.assertAlmostEqual(steps["sensor_alert"], 2.0, delta=0.3)
        self.assertAlmostEqual(steps["sensor_alert_cleared"], 6.0, delta=0.3)
        with self.assertRaises(demo_device.SceneError):
            self._sensor(alerts=2)


class TestDocs(unittest.TestCase):
    def test_15_relative_links_exist(self):
        broken, checked = [], 0
        for doc in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]:
            text = re.sub(r"```.*?```|`[^`\n]*`", "", doc.read_text(encoding="utf-8"), flags=re.S)
            for target in re.findall(r"\]\(<?([^)\s>]+)", text):
                if re.match(r"[a-z][a-z0-9+.-]*:|#", target, re.I):
                    continue
                checked += 1
                if not (doc.parent / unquote(target.split("#")[0])).exists():
                    broken.append(f"{doc.name}: {target}")
        self.assertGreater(checked, 0)
        self.assertEqual(broken, [])

    def test_16_api_routes_documented(self):
        source = (ROOT / "backend" / "app.py").read_text(encoding="utf-8")
        routes = re.findall(r"@app\.\w+\(\s*[\"'](/api/[^\"']*)", source)
        self.assertGreater(len(routes), 0)
        table = re.findall(r"^\| GET \| `([^`]+)`", (ROOT / "docs" / "api.md").read_text(encoding="utf-8"), re.M)
        self.assertEqual(sorted(set(routes) - set(table)), [])

    def test_17_analytics_example_matches_config(self):
        doc = (ROOT / "docs" / "analytics.md").read_text(encoding="utf-8")
        blocks = [yaml.safe_load(b) for b in re.findall(r"```yaml\n(.*?)```", doc, re.S)]
        trackers = [b["analytics"]["tracker"] for b in blocks if "analytics" in b]
        config = yaml.safe_load((ROOT / "config" / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(trackers, [config["analytics"]["tracker"]])


if __name__ == "__main__":
    unittest.main()
